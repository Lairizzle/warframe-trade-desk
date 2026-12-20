"""Read-only Warframe inventory acquisition for Linux/Proton.

The login JSON fallback handles the post-Tau layout discussed in WFHelper issue
#94 / the SunlessDantes WFHelper fork. The legacy URL-token signature remains
as a fallback. No process memory is written.
"""
from __future__ import annotations

import os
import re
import urllib.parse
from dataclasses import dataclass
from typing import Iterator

import httpx

CHUNK_SIZE = 16 * 1024 * 1024
OVERLAP = 16 * 1024
ACCOUNT_RE = re.compile(rb'([0-9a-fA-F]{24})')
LEGACY_RE = re.compile(rb'(?:\?|&)accountId=([0-9a-fA-F]{24})&nonce=(\d{1,24})')
ID_RE = re.compile(rb'["\']id["\']\s*:\s*["\']([0-9a-fA-F]{24})["\']', re.I)
NONCE_RE = re.compile(rb'["\']Nonce["\']\s*:\s*["\']?(\d{1,24})["\']?', re.I)

@dataclass
class Candidate:
    account_id: str
    nonce: str
    source: str


def find_warframe_pid() -> int:
    matches: list[tuple[int, float]] = []
    for entry in os.listdir('/proc'):
        if not entry.isdigit():
            continue
        pid = int(entry)
        try:
            comm = open(f'/proc/{pid}/comm', encoding='utf-8').read().strip().lower()
            if 'warframe' not in comm:
                continue
            stat = open(f'/proc/{pid}/stat', encoding='utf-8').read()
            # starttime is field 22; comm can contain spaces, so split after final ')'.
            rest = stat[stat.rfind(')') + 2:].split()
            starttime = float(rest[19]) if len(rest) > 19 else 0.0
            matches.append((pid, starttime))
        except (OSError, ValueError, IndexError):
            continue
    if not matches:
        raise RuntimeError('Could not find a running Warframe process. Start Warframe and finish logging in.')
    return max(matches, key=lambda x: x[1])[0]


def readable_regions(pid: int) -> list[tuple[int, int, str]]:
    regions = []
    with open(f'/proc/{pid}/maps', encoding='utf-8', errors='replace') as f:
        for line in f:
            parts = line.rstrip().split(maxsplit=5)
            if len(parts) < 5 or 'r' not in parts[1] or 'w' not in parts[1] or 'p' not in parts[1]:
                continue
            path = parts[5] if len(parts) == 6 else ''
            if path.startswith(('/dev/', '[vvar]', '[vdso]', '[vsyscall]')):
                continue
            try:
                lo, hi = (int(x, 16) for x in parts[0].split('-', 1))
            except ValueError:
                continue
            if hi > lo:
                regions.append((lo, hi, path))
    # Match the fork's strategy: anonymous writable regions first, then file-backed.
    regions.sort(key=lambda r: (bool(r[2]), r[0]))
    return regions


def candidates_in(data: bytes) -> list[Candidate]:
    found: list[Candidate] = []
    for m in LEGACY_RE.finditer(data):
        found.append(Candidate(m.group(1).decode().lower(), m.group(2).decode(), 'legacy-url'))
    # The Tau-era login response can put Nonce before id. Pair the closest values
    # in a bounded neighborhood, searching in either direction.
    ids = list(ID_RE.finditer(data))
    nonces = list(NONCE_RE.finditer(data))
    for ident in ids:
        nearby = [n for n in nonces if abs(n.start() - ident.start()) <= 8192]
        if not nearby:
            continue
        nonce = min(nearby, key=lambda n: abs(n.start() - ident.start()))
        found.append(Candidate(ident.group(1).decode().lower(), nonce.group(1).decode(), 'login-json'))
    return found


def scan_process(pid: int) -> tuple[Candidate, dict]:
    regions = readable_regions(pid)
    mem_path = f'/proc/{pid}/mem'
    try:
        fd = os.open(mem_path, os.O_RDONLY)
    except OSError as e:
        raise RuntimeError(f'Cannot open {mem_path}: {e}. Check ptrace_scope and run as the same user as Warframe.') from e

    stats = {'regions': 0, 'bytes_read': 0, 'read_errors': 0, 'candidate_count': 0}
    candidates: dict[tuple[str, str], Candidate] = {}
    try:
        for start, end, _path in regions:
            stats['regions'] += 1
            pos = start
            carry = b''
            while pos < end:
                want = min(CHUNK_SIZE, end - pos)
                try:
                    block = os.pread(fd, want, pos)
                except OSError:
                    stats['read_errors'] += 1
                    pos += want
                    carry = b''
                    continue
                if not block:
                    pos += want
                    carry = b''
                    continue
                stats['bytes_read'] += len(block)
                data = carry + block
                for item in candidates_in(data):
                    candidates[(item.account_id, item.nonce)] = item
                carry = data[-OVERLAP:] if len(data) > OVERLAP else data
                pos += len(block)
                if len(block) < want:
                    # Do not abandon the rest of this mapping after a short read.
                    pos += want - len(block)
                    carry = b''
            # A legacy signature or a login pair is session-specific. Keep scanning
            # all regions to avoid choosing stale duplicates from an earlier mapping.
    finally:
        os.close(fd)
    stats['candidate_count'] = len(candidates)
    if not candidates:
        mib = stats['bytes_read'] / (1024 * 1024)
        raise RuntimeError(
            f'No supported login token found. Scanned {stats["regions"]} readable mappings '
            f'({mib:.0f} MiB); read errors: {stats["read_errors"]}. '
            'Restart Warframe, log in, wait for inventory sync, then retry.'
        )
    # If multiple distinct credentials are present, refuse to guess.
    if len(candidates) > 1:
        # Prefer the post-Tau JSON candidate only if it is the sole JSON candidate.
        json_candidates = [c for c in candidates.values() if c.source == 'login-json']
        if len(json_candidates) == 1:
            return json_candidates[0], stats
        raise RuntimeError(f'Found {len(candidates)} distinct login candidates; refusing to guess. Restart Warframe and retry.')
    return next(iter(candidates.values())), stats


async def fetch_inventory_from_game() -> tuple[dict, dict]:
    pid = find_warframe_pid()
    candidate, stats = scan_process(pid)
    params = {'accountId': candidate.account_id, 'nonce': candidate.nonce}
    headers = {'User-Agent': 'WarframeInventoryManager/1.0', 'Accept': 'application/json'}
    errors = []
    async with httpx.AsyncClient(timeout=45, headers=headers, follow_redirects=True) as client:
        for host in ('https://api.warframe.com', 'https://mobile.warframe.com'):
            url = host + '/api/inventory.php'
            try:
                response = await client.get(url, params=params)
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    raise RuntimeError('Inventory endpoint returned a non-object JSON response.')
                # Reject HTML/error objects masquerading as successful JSON.
                if payload.get('error') or payload.get('Error'):
                    raise RuntimeError(str(payload.get('error') or payload.get('Error')))
                if not any(k in payload for k in ('Inventory', 'Suits', 'MiscItems', 'RegularCredits', 'LastInventorySync')):
                    raise RuntimeError('Response JSON did not contain recognizable Warframe inventory fields.')
                return payload, {'pid': pid, 'source': candidate.source, **stats, 'endpoint': host}
            except Exception as e:
                errors.append(f'{host}: {e}')
    raise RuntimeError('Inventory request failed: ' + ' | '.join(errors))
