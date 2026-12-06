# Security policy

## Supported versions

Only the latest release receives security fixes.

## Reporting a vulnerability

Please **do not open a public issue**. Report privately through
[GitHub private vulnerability reporting](https://github.com/codeaiforge/thermal-hub/security/advisories/new)
or by email to **dsofianos@codeaiforge.com**. Include the affected version, a description and,
if possible, steps to reproduce. You will get an answer within 7 days.

## Threat model

ThermalHub controls cooling hardware, so a compromise could stress or damage a computer. The
design limits what an attacker can do:

* The HTTP API is protected by a bearer token (compared in constant time). Anyone with the token
  can change fan speeds **within the configured floors** — the floors are enforced by the
  service, not the client — but cannot run code or read files.
* The service runs as the unprivileged `thermalhub` user in a hardened systemd sandbox.
  Exception: the NVIDIA opt-in (`--nvidia-control`) runs it as root, because NVML requires that.
* Plain HTTP on the local network exposes the token to anyone who can sniff that network. Use
  Tailscale (`tailscale serve`) or another TLS proxy on untrusted networks, and never forward the
  port to the internet.
* Settings that could lock you out or widen exposure (listen address, port) are only accepted
  from `/etc/thermalhub/config.json`, not from the API.

Out of scope: attacks that require root on the machine, and physical access.
