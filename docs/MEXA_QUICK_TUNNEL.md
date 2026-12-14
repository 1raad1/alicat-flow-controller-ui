# Temporary relay on the flow-controller PC

The flow app starts an internal loopback MEXA relay and publishes it through
Wormhole (`wormhole.bar`, not Magic Wormhole). No third PC, hosting account,
domain or router port forwarding is needed. The receiver connects locally.
The analyser PC sends measurements to the public WSS address. The two
connection choices are Wormhole and Direct LAN; Direct LAN is the backup on
a trusted, approved network. See [MEXA setup](MEXA_SETUP.md) for that route.

Temporary tunnels have no guaranteed uptime. Keep the flow PC awake. A
registered tunnel does not establish that the analyser PC can reach it or
that measurements are suitable for experimental use.

## Start a session

1. Restart the updated flow app. Use **Wormhole (outbound WSS)** in the analyser
   bridge. The existing **Internet relay (outbound WSS)** option, including the
   28 August bridge package, works unchanged; no reinstall or Wormhole helper
   is needed on the analyser PC. Close the original HORIBA app before the
   replacement bridge takes ownership of the COM port.
2. Read the 4-digit **Shared key** in the analyser bridge. It authenticates
   measurements and is different from the relay publisher key. Bridges from
   before the 4-digit keys show a long key; that still works if you copy it.
3. In the flow app's **NO Analyser** tab, select **Wormhole (temporary hosting
   on this PC)**.
   Type the shared key. Choose whether to save received logs and select a
   folder if logging is on. Live optimiser capture requires receiver logs.
   To keep one address through dropped links, also set a
   [fixed address](#fixed-address-optional).
4. Confirm UCL permits the service and the transfer of your data. Tick
   **Allow temporary publishing through Wormhole**, then click
   **Start temporary relay**. The app prepares the helper and connects the
   receiver to its private relay once the tunnel registers.
5. Click **Copy pairing (URL + key)** (or **Copy URL** and **Copy publisher key**
   separately) and click **Paste pairing** in the analyser bridge — or type the
   short tunnel code shown above the URL (e.g. `amber-fox-12`) and the 4-digit
   publisher key directly. The bridge expands a short tunnel code to its full
   `wss://<code>.wormhole.bar/mexa` address automatically.
   Older bridges labelled **Internet relay (outbound WSS)** need the full
   `wss://.../mexa` URL pasted into Relay URL, and the long key from **Copy
   long key** in Relay publisher key. A bridge installed before 10 December
   2026 refuses the 4-digit publisher key with "Use a randomly generated key
   of 32–128 printable ASCII characters"; the long key is for those builds.
   Select **Wormhole (outbound WSS)** on the bridge, or its older **Internet
   relay (outbound WSS)** label, not Direct LAN.
6. Start the bridge with **Simulation only** first. Confirm fresh readings at
   the flow app. A registered tunnel alone does not prove that the analyser
   PC can reach it. Simulation cannot be used for live optimisation.
7. Stop the bridge before switching from simulation to real acquisition.
   Check sampling suitability and real readings before confirming hardware
   validation. This network setup does not validate NH3/H2 exhaust measurements.

The analyser PC and flow PC can save logs independently. Fresh out-of-range
readings and all available channels still arrive, with invalid flags intact.
Invalid and simulated readings remain excluded from live optimisation.

## Stopping and interruptions

**Stop temporary relay** closes the receiver, private relay and helper.
Closing the flow app also stops its host. These actions add no burner commands.
An interruption invalidates live capture; the operator must restart capture
after the connection recovers. Stale readings cannot become optimiser inputs.

The sender retries when its connection drops. Without a fixed address,
Wormhole gives the helper a new random public address every time its link to
Wormhole drops and comes back, however briefly. The flow app displays the new
URL and asks you to copy it to the bridge and reconnect. The publisher key
stays the same during that host session. Stop/start creates fresh keys and a
new address, so enter both again. If recovery times out, start a fresh session.

With a [fixed address](#fixed-address-optional) the address does not change,
so the bridge's own retry reconnects it and nothing has to be copied. Live
capture still has to be restarted after any interruption.

## Fixed address (optional)

Type a name in **Fixed address** before starting the relay and the tunnel is
always `wss://<name>.wormhole.bar/mexa`: after a dropped link, and again in
the next session. The flow app remembers the name (never a key) in
`mexa_prefs.json`. Leave the box blank for a random address, as before.

1. Click **Sign in with GitHub…** once on the flow PC. The helper opens the
   browser for Wormhole's own GitHub sign-in, which asks for read-only access
   to your public profile, and waits two minutes for you to approve it. The
   helper keeps the resulting token in `%USERPROFILE%\.wormhole\config.json`;
   the flow app never reads it. The card then shows who is signed in.
2. Choose a name of 3–32 lowercase letters, digits or hyphens. Wormhole
   reserves it for your account the first time it is used. **An account holds
   at most three names and Wormhole offers no way to release one**, so choose
   one name and keep it. Anyone who knows the address can try publisher keys,
   so do not use a name that is easy to guess; `rig-7k2m9x` is better than
   `ucl-burner`.
3. Start the relay and give the bridge the tunnel code once. The publisher key
   is still new on every start, so type its four digits into the bridge at the
   start of each session.

While the relay runs with a fixed address, a dropped link is waited out for as
long as it lasts instead of failing after 90 seconds. If the helper stays
offline for 90 seconds or exits, the app replaces it and the new helper
registers the same address with the same keys. The relay stops with the reason
if Wormhole refuses the name: not signed in, the name belongs to another
account, the account already holds three names, or another running tunnel is
using the name. One name serves one flow PC at a time.

Recovery at a fixed address has been checked against a simulated helper only,
not yet against the Wormhole service. Version 0.2.1 of the helper registers
twice after a reconnect, so expect the bridge to connect, drop once and
connect again a few seconds later.

There is no provider selector or external receiver URL/key setup. Stop the
current connection before changing between Wormhole and Direct LAN.

## Helper installation

Leave **Tunnel helper** blank for automatic installation on Windows x64.
The app downloads the official Wormhole v0.2.1 ZIP (3.6 MB) from GitHub,
verifies its SHA-256, and copies only `wormhole.exe` from it. It then verifies
the executable's size and SHA-256. Unexpected downloads are not executed.

```text
ZIP: 2ce5e4ae45044231d31d42f221bbe1dee4af3b1f434c286d82f15ac540e8e0a7
EXE: 7ecd85e1c545871f39ac0a4c64ffc06280f21bd7532aa127c6782c8816ae95ef
```

The helper is cached at
`%USERPROFILE%\.flow-controller-v3\tools\wormhole-0.2.1\wormhole.exe`.
Each start checks the cached executable. A mismatched existing file is not
overwritten. The app does not install a service, change PATH, request admin
rights or configure startup at login. Wormhole runs with its traffic inspector
disabled. Without a fixed address it runs anonymously. With one, it presents
the sign-in token the helper stored, so Wormhole can link the tunnel to that
GitHub account.

On another platform, or if downloads are restricted, obtain the executable
from the [official Wormhole release](https://github.com/MuhammadHananAsghar/wormhole/releases/tag/v0.2.1)
and use **Select helper**. Manually selected helpers are not checked against
the pinned Windows hash. Only select an executable you trust.

## Network access and privacy

Wormhole needs approved outbound HTTPS/WSS on TCP 443. The flow PC connects
to `relay.wormhole.bar`; the analyser connects to the generated
`*.wormhole.bar` address. GitHub HTTPS access is needed for automatic helper
download. The flow app listens only on `127.0.0.1`, never on the Wi-Fi address.
No inbound firewall rule or port forwarding is required on either PC.

If startup fails, ask IT to review these destinations and outbound WebSocket
access. Network policies can differ between PCs or change later. Do not
disable certificate verification, change DNS to evade a block, or disable
Windows Firewall. A working browser or Jump connection is not proof that a
tunnel service is permitted.

The relay requires separate random publisher and receiver keys. The publisher
key and the analyser shared key are 4 digits so they can be read across and
typed. The relay checks at most five wrong publisher keys a minute, then
refuses publishers until the minute has passed, so all 10,000 keys would take
more than a day to try. The long receiver
key stays inside the flow app. The analyser shared key signs samples and is
never sent to the tunnel provider. Keys are not saved in preferences,
measurement logs or helper arguments/environment. A 4-digit shared key does
not stop someone who already holds the session's URL and publisher key from
working it out, so treat the URL as part of the secret and stop the relay when
the session ends.

Wormhole and its hosting infrastructure terminate TLS and can see forwarded
measurements and the publisher access key. Sample signatures protect
authenticity, not confidentiality from the provider. Confirm data-transfer
approval before sending real measurements. The local relay saves no data;
the two apps retain their independent logging choices.

Each connection pair uses a fresh receiver challenge and HMAC-SHA256 sample
signatures, so a previous session's record cannot be replayed as a new
measurement. The relay accepts one publisher and one receiver, refuses
browser-origin connections and rejects commands. MEAS/STANDBY remain confirmed
local actions in the analyser bridge. Do not enable packet/frame debug logging;
authentication frames contain access keys.

Clients use the operating system's configured proxy where supported. A SOCKS
proxy may need the optional `python-socks[asyncio]` dependency, which is not
included. Ask IT for the approved route if proxy connection fails; do not
disable certificate checks.

## Reconnects and troubleshooting

The sender retries after an outage with a bounded delay up to 15 seconds. A
peer disconnect closes the pair and requires a fresh handshake. The bridge
sends only readings acquired after pairing; it does not upload saved logs or
replay an outage backlog. Enable source logging if you need those readings
retained on the analyser PC.

Sequence gaps, duplicate records, changed sources, stale/future timestamps,
authentication failures and disconnects interrupt live capture. The normal
five-second freshness limit and one-second future-clock tolerance still apply.
Resettle and start a new live window after recovery. Reconnection never changes
flows or resumes an experiment.

- **Cannot reach Wormhole:** check the app's startup error and ask IT about
  approved outbound WSS access to the destinations above. Do not change DNS or
  firewall settings to evade a block.
- **Relay access denied:** type the publisher key from the active flow-app
  session into the analyser bridge. It is not the analyser shared key.
- **Too many wrong relay keys:** five wrong publisher keys were tried within a
  minute. Correct the key and wait; the bridge retries on its own.
- **Role already connected:** stop the other bridge using that session. The
  relay does not silently replace an existing connection.
- **Waiting for the other PC:** confirm the bridge is running with the current
  URL and publisher key. A restarted host has new credentials.
- **The address keeps changing:** an anonymous tunnel gets a new address after
  every dropped link. Set a [fixed address](#fixed-address-optional), and keep
  the flow PC awake and on a wired network where possible.
- **Shared-key authentication failed:** click **Change key / logging** in the
  flow app, correct the 4-digit shared key from the current bridge window, and
  click **Reconnect MEXA** — there is no need to restart the Wormhole tunnel.
  A bridge relaunch generates a new shared key.
- **Certificate verification failed:** ask IT to investigate the certificate
  chain, hostname or PC clock. Do not use an insecure override.
- **Stale/future samples:** the flow app states how far apart the two PC
  clocks are and which is ahead. A reading stamped more than 1 s ahead of the
  flow PC, or arriving more than 5 s after its stamp, is refused. Use **Sync
  now** in Windows Date & time settings on both PCs; the receiver reconnects
  by itself. If the clocks agree, investigate latency or suspended
  applications. Do not extend the age limit to accept delayed data.
- **No reply from the analyser on COMx:** the port opened but nothing
  answered. Check the analyser is switched on, the RS-232 cable, and that the
  chosen port is the analyser's.
- **COMx is in use by another program:** close the HORIBA MEXA-584L
  application. The bridge takes the port as soon as it is free.

If a publisher key is exposed, stop the temporary relay and start a new session,
then enter the new URL and publisher key. If the analyser shared key is exposed,
relaunch the bridge and type its new key into the receiver. These are independent
keys. Follow [instrument validation and optimiser guidance](MEXA_SETUP.md)
before using real measurements.

Implementation reference: [Wormhole v0.2.1 client](https://github.com/MuhammadHananAsghar/wormhole/tree/v0.2.1).
