# Warframe Trade Desk — NixOS / Home Manager package

This packages the original Python v0.5.1 application. It deliberately does not use the incomplete Rust rewrite.

## Package behavior

- Installs a `warframe-trade-desk` command.
- Python and all application dependencies are supplied by the Nix store.
- No pip, virtualenv, `nix-shell`, or separately installed Python is needed at runtime.
- SQLite and session data live outside the immutable Nix store at
  `~/.local/share/warframe-trade-desk/` (or `$XDG_DATA_HOME/warframe-trade-desk/`).
- Session file is written with mode 0600.
- Templates are resolved relative to the installed application, not the current directory.
- Server binds to `127.0.0.1:8765`, matching the original application.

After starting the command, open http://127.0.0.1:8765 in Firefox.

## Install through Home Manager

Put this extracted directory somewhere stable inside your Nix configuration, for example:

```text
~/nixos-config/packages/warframe-trade-desk/
```

In the top-level `flake.nix`, add the input:

```nix
inputs.warframe-trade-desk.url = "path:./packages/warframe-trade-desk";
```

Make the input available to your Home Manager module. For example, if your flake currently has:

```nix
outputs = { self, nixpkgs, home-manager, ... }@inputs: {
  # ...
};
```

then add this to the Home Manager user's module list:

```nix
imports = [
  inputs.warframe-trade-desk.homeManagerModules.default
];
```

If your configuration already passes `inputs` through `extraSpecialArgs`, use that existing pattern. Do not add a second `imports` attribute; merge this module into the existing list.

Rebuild using your existing Home Manager command, for example:

```bash
home-manager switch --flake ~/nixos-config#<your-home-config>
```

Or, if Home Manager is integrated into your NixOS flake:

```bash
sudo nixos-rebuild switch --flake ~/nixos-config#<your-host>
```

## Launch

```bash
warframe-trade-desk
```

Leave the terminal running and open `http://127.0.0.1:8765` in Firefox. Stop the server with Ctrl+C.

You can also test the package directly from this directory before adding it to Home Manager:

```bash
nix build .#default
./result/bin/warframe-trade-desk
```

## Preserve existing data

The previous version stored its database and session under the old project directory's `data/` folder. Stop the old app and copy the files once:

```bash
mkdir -p ~/.local/share/warframe-trade-desk
cp /path/to/old/project/data/inventory_manager.sqlite3 ~/.local/share/warframe-trade-desk/
cp /path/to/old/project/data/wfm_session.json ~/.local/share/warframe-trade-desk/
chmod 600 ~/.local/share/warframe-trade-desk/wfm_session.json
```

Replace `/path/to/old/project` with the actual old project directory. Back up the database before migrating, and do not overwrite a newer database with an older copy.

## Niri / Wayland

This is a local web application, not a GTK, Qt, Electron, or OpenGL desktop window. It does not need a Wayland rendering backend. Run the server from a terminal in Niri and open its localhost URL in Firefox. Firefox can continue running natively under Wayland. This avoids the GLX/EGL/WGPU window-surface issues from the Rust GUI experiments.

## Inventory capture permissions

Inventory capture reads Warframe's `/proc/<pid>/maps` and `/proc/<pid>/mem` as the same Linux user. The package does not bypass Linux ptrace/process access controls and does not change `kernel.yama.ptrace_scope`. If the kernel denies access, the app will report that limitation. This package does not require weakening system-wide security settings.
