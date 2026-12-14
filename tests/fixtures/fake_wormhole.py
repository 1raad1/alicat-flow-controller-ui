"""Synthetic helper lifecycle output. No network or instrument access."""
import sys
import time

mode = sys.argv[1]
if mode == "blocked":
    print("x509: certificate valid for blocked-due-to-malware.ucl.ac.uk secret-value", flush=True)
    raise SystemExit(1)
if mode == "exit":
    print("arbitrary error secret-value", flush=True)
    raise SystemExit(1)
if mode == "noauth":
    print("Error: custom subdomains require authentication. Run 'wormhole login' first", flush=True)
    print("Usage:\n  wormhole http [port] [flags]", flush=True)
    raise SystemExit(1)
print("6:49PM INF status changed status=connecting", flush=True)
if mode in ("taken", "busy"):
    reason = "is reserved by another user." if mode == "taken" else "is already in use."
    while True:
        print('6:49PM WRN disconnected from relay error="registering tunnel: registration failed: '
              f'Subdomain \\"secret-value\\" {reason}"', flush=True)
        print("6:49PM INF status changed status=reconnecting", flush=True)
        time.sleep(.1)
if mode not in ("silent", "retry"):
    print("6:49PM INF status changed status=online", flush=True)
    print("6:49PM INF tunnel established url=https://test-one.wormhole.bar", flush=True)
if mode in ("recover", "change", "stale"):
    time.sleep(.4)
    print("6:49PM INF status changed status=reconnecting", flush=True)
    time.sleep(.4)
    print("6:49PM INF status changed status=online", flush=True)
    if mode == "stale":
        print("Forwarding: https://test-one.wormhole.bar -> http://localhost:1234", flush=True)
    else:
        name = "test-two" if mode == "change" else "test-one"
        print(f"6:49PM INF reconnected url=https://{name}.wormhole.bar", flush=True)
if mode in ("outage", "crash"):
    # The link drops and this helper never gets it back, or the helper dies.
    time.sleep(.3)
    if mode == "crash":
        raise SystemExit(1)
    print("6:49PM INF status changed status=reconnecting", flush=True)
while True:
    if mode == "retry":
        print("6:49PM INF status changed status=reconnecting", flush=True)
    time.sleep(.1)
