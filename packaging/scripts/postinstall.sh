#!/bin/sh
# Runs after install and upgrade (deb: configure; rpm: 1/2; Arch: post_install/post_upgrade).
# Creates the service user, Python environment and configuration, applies permissions,
# detects the fan controller and (re)starts the service. Never fails the package transaction.
/opt/thermalhub/setup/install.sh --package || \
  echo "ThermalHub: setup reported a problem. Run: sudo thermalhub-setup"
exit 0
