# Add `warframe-trade-desk` to the inputs of your top-level flake:
#
# inputs.warframe-trade-desk.url = "path:./packages/warframe-trade-desk";
#
# Then import this module in the Home Manager user's module list:
#
# imports = [ inputs.warframe-trade-desk.homeManagerModules.default ];
#
# The module adds the packaged `warframe-trade-desk` command to home.packages.
