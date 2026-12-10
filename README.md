<h1 align="center">Alicat Flow Controller</h1>

<p align="center">
  Windows desktop control, live monitoring, sequence replay and data logging
  for Alicat mass flow controllers, built for an ammonia/hydrogen
  rich-quench-lean (RQL) burner rig.
</p>

<p align="center">
  <img alt="Platform: Windows 10/11" src="https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078D6">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white">
  <img alt="Qt for Python (PySide6)" src="https://img.shields.io/badge/UI-PySide6%20%2F%20Qt-41CD52?logo=qt&logoColor=white">
  <img alt="Version 4.0.0" src="https://img.shields.io/badge/version-4.0.0-informational">
</p>

<p align="center">
  <a href="#1-install-and-connect">Install</a> ·
  <a href="#2-operation">Operation</a> ·
  <a href="#3-combustion-calculations">Calculations</a> ·
  <a href="#4-bayesian-optimiser-theory">Optimiser theory</a> ·
  <a href="#5-bayesian-optimiser-running-a-campaign">Running a campaign</a> ·
  <a href="#64-troubleshooting">Troubleshooting</a>
</p>

https://github.com/user-attachments/assets/5711b1a9-1fce-4921-918c-9869ef5d3f1e

<p align="center"><sub>
  A recorded sequence replayed on the rig while the controller interface and
  burner response are monitored. 90-second excerpt, shown at 2x speed. Recorded with
  version 3; the window is laid out differently in version 4.
</sub></p>

> [!WARNING]
> This is a supervisory control interface, not a safety system. Physical
> interlocks and independent emergency shutdown protection must not depend on
> Windows, Python, or the USB serial connection. Closing the application does
> not make a controller forget its last setpoint; use **Zero all** before
> shutdown when the process requires it.

This is the one manual for the application. Each calculation is explained once, and later sections
refer back to it.

| Section | Covers |
| --- | --- |
| [1. Install and connect](#1-install-and-connect) | installation, requirements, scanning and connecting the controllers |
| [2. Operation](#2-operation) | modes, the interface, set points, zero commands and ramps, sequences, logging, the LabVIEW trigger, the analyser link |
| [3. Combustion calculations](#3-combustion-calculations) | gas properties, stoichiometric air, equivalence ratio, thermal input, bulk velocity, flow targets |
| [4. Bayesian optimiser: theory](#4-bayesian-optimiser-theory) | the search for low corrected NO: variables, measured point, pressure responses, timing, model, convergence, maps |
| [5. Bayesian optimiser: running a campaign](#5-bayesian-optimiser-running-a-campaign) | set-up, pressure recording, one test step by step, saved records |
| [6. Files, development and troubleshooting](#6-files-development-and-troubleshooting) | data files, project layout, tests, common faults, performance optimisations |
| [7. References](#7-references) | sources of the methods |

Each quantity the program calculates is given as an equation, followed by a link to the line of
code that evaluates it. Code links have the form `file.py:N` and open that line. The box beside or
below an equation quotes the lines that evaluate it, and a line holding `...` marks code left out
between two quoted pieces. `scripts/check_manual_links.py` checks that every link still points at a
real line and that every box still matches the source.

Tolerances, counts and timeouts are engineering choices of this application unless a citation says
otherwise. Each one is given with its value and the line that sets it.

Three hardware guides stay separate, because they are used away from this application or ship
with the analyser bridge:

| Guide | Covers |
| --- | --- |
| [MEXA setup](docs/MEXA_SETUP.md) | the MEXA-584L reader on the analyser PC, Direct LAN, instrument validation |
| [Wormhole setup](docs/MEXA_QUICK_TUNNEL.md) | the temporary relay hosted on the flow-controller PC |
| [Camera setup](docs/CAMERA.md) | the USB DSLR, live view, capture, timelapse and the Canon runtime |

## 1. Install and connect

### 1.1 Install and run

| Requirement | Detail |
| --- | --- |
| Operating system | Windows 10 or 11 |
| Python | 64-bit, 3.11 or newer |
| Serial adapter | USB-to-serial, matching the rig's electrical interface. RS-232 and RS-485 are not interchangeable. |
| Controllers | Alicat, each with a unique single-letter address |
| Camera (optional) | .NET Framework 4.8 or newer |

1. Extract the complete application ZIP.
2. Double-click `install.bat`. Run it again after an upgrade.
3. Double-click `run.bat`.

`install.bat` puts the virtual environment in `%USERPROFILE%\.flow-controller-v3\venv`, which
keeps PySide6's deeply nested files out of OneDrive and avoids Windows path-length failures. It
also installs Python.NET, verifies the bundled camera libraries and reports a missing .NET
Framework before it declares the installation complete. The download includes the 64-bit Canon
SDK ([Camera setup](docs/CAMERA.md)).

To run from PowerShell instead (`python -m flow_controller` is equivalent):

```powershell
& "$env:USERPROFILE\.flow-controller-v3\venv\Scripts\python.exe" run.py
```

`uninstall.bat` removes `%USERPROFILE%\.flow-controller-v3` and an older local `.venv`. It leaves
Python, the source folder, logs, sequences and preference files in place.

### 1.2 Manual installation

The pinned `requirements.txt` installs the application with Excel-export support:

```powershell
python -m venv "$env:USERPROFILE\.flow-controller-v3\venv"
& "$env:USERPROFILE\.flow-controller-v3\venv\Scripts\python.exe" -m pip install --upgrade pip
& "$env:USERPROFILE\.flow-controller-v3\venv\Scripts\python.exe" -m pip install -r requirements.txt
```

For development or a minimal install, use the package metadata. Add `.[xlsx]` for Excel export.

```powershell
python -m pip install -e .
```

Reading LabVIEW TDMS pressure files ([Section 5.3](#53-pressure-recording-set-up)) needs the
optional `npTDMS` package. A campaign without pressure does not need it.

```powershell
& "$env:USERPROFILE\.flow-controller-v3\venv\Scripts\python.exe" -m pip install -r requirements-pressure.txt
```

For a package installation, use `python -m pip install -e ".[pressure]"`.

### 1.3 First connection

1. Open **Connection**.
2. Select the COM port and baud rate.
3. Click **Scan A-Z**.
4. Assign a gas and a zone to each controller you intend to use.
5. Select those controllers and click **Connect Selected**. Connecting starts the live readings;
   confirm that they are plausible. **Disconnect** stops them.
6. Open **Operation** to enter set points, start logging or run a saved sequence.

| Rule | Value | Code |
| --- | --- | --- |
| Default baud rate | 57,600 | [`session.py:91`](flow_controller/core/session.py#L91) |
| Addresses probed by a scan | `A` to `Z` | [`session.py:49`](flow_controller/core/session.py#L49) |
| Gas list offered for a controller | the table that device reports | [`discovery.py:123`](flow_controller/services/discovery.py#L123) |

The application does not reconfigure the instruments, so every device on the bus must already use
the selected baud rate. Alicat's common factory default is 19,200. Check the device settings
before treating a failed scan as a wiring fault.

## 2. Operation

### 2.1 Operating modes

The application starts in **Standard** mode on every launch
([`session.py:310`](flow_controller/core/session.py#L310)). Connecting a full RQL assignment does
not switch modes.

| Mode | Use it for | Calculations |
| --- | --- | --- |
| **Standard** | general multi-channel control | all assigned controllers, totalled by gas |
| **Staged (RQL)** | Stage 1, Stage 2 and pilot operation | each controller's gas and stage role |

Every assigned controller is monitored and logged in both modes. A controller assigned to
**General**, or to a gas and zone pair without a role, is left out of the staged calculations. The
roles are ([`roles.py:58`](flow_controller/domain/roles.py#L58)):

| Zone in the assignment list | Stage | Gases with a role |
| --- | --- | --- |
| **Zone 1** | Stage 1 (rich) | NH3, H2, CH4, Air |
| **Zone 2** | Stage 2 (lean) | NH3, H2, CH4, Air |
| **Pilot** | pilot, counted in Stage 1 | NH3, H2 or CH4 |

The staged target-flow calculator is enabled for two assignments, each with exactly one pilot line
([`assignments.py:41`](flow_controller/domain/assignments.py#L41)):

| Assignment | Lines required | Code |
| --- | --- | --- |
| Full RQL | NH3, H2 and Air in both zones | [`assignments.py:15`](flow_controller/domain/assignments.py#L15) |
| Rich + quench-air | NH3, H2 and Air in Zone 1, Air in Zone 2 | [`assignments.py:20`](flow_controller/domain/assignments.py#L20) |

The calculator takes thermal input, H2 fraction by volume, Stage 1 fuel split, Stage 1 phi and
global phi, and evaluates the flow targets of [Section 3.5](#35-flow-targets). It stores the
targets and sends nothing ([`session.py:2282`](flow_controller/core/session.py#L2282)). Review them
before using **Set all flows**.

### 2.2 Interface

| Tab | What you do there |
| --- | --- |
| **Connection** | choose serial settings, scan the bus, inspect gas tables, assign roles, connect controllers, check live telemetry |
| **Operation** | enter set points, set ramps and display scales, start logs, calculate staged targets, run sequences, read the system log |
| **Graphs** | plot flow, set point, pressure, temperature, set-point error or valve drive, and export the retained history |
| **NO Analyser** | connect the analyser stream and configure received-data logging ([Section 2.7](#27-mexa-analyser-link)) |
| **Camera** | discover USB cameras, choose the photo folder, control live view and capture ([Camera setup](docs/CAMERA.md)) |
| **Bayesian Optimiser** | run a Bayesian campaign: suggest a test, measure it, read the model, the history and the maps ([Section 5](#5-bayesian-optimiser-running-a-campaign)) |

**Window.** There is no title bar. The first row holds the tabs, the logging state, the appearance
button and the minimise, maximise and close buttons. Drag an empty part of that row, or
the name at the top of the sidebar, to move the window, and drag an edge or a corner to resize it
([`qt_main_window.py:417`](flow_controller/ui/qt_main_window.py#L417), [`qt_win_frame.py:341`](flow_controller/ui/qt_win_frame.py#L341)). Off Windows
the system's own title bar is kept ([`qt_win_frame.py:138`](flow_controller/ui/qt_win_frame.py#L138)).

| In the first row | Shows | Click to | Code |
| --- | --- | --- | --- |
| Logging state | **Not logging**, in amber while monitoring runs with no log open. **REC** and the file name while a log is being written. | start or stop the log | [`qt_main_window.py:715`](flow_controller/ui/qt_main_window.py#L715) |
| Gear | | open the appearance menu: **Dark**, **Light**, **Opaque window** and **Tint** | [`qt_main_window.py:881`](flow_controller/ui/qt_main_window.py#L881) |

**Sidebar.** Drag its right edge to set its width, from 216 to 460 pixels at the default scale
([`qt_sidebar.py:40`](flow_controller/ui/qt_sidebar.py#L40)).

| Section | Contents | Code |
| --- | --- | --- |
| **Controllers** | shown while the controllers are connected: one row per assigned controller, with its unit, gas, flow in SLPM and set-point field. Rows are under a heading per burner stage in staged mode and in one list otherwise, as on the **Operation** tab. | [`qt_sidebar.py:500`](flow_controller/ui/qt_sidebar.py#L500) |
| **Camera** | **Open** shows a small camera view with a **Live view** button. **Camera tab** opens the full controls. | [`qt_sidebar.py:649`](flow_controller/ui/qt_sidebar.py#L649) |
| **Sequences** | every saved sequence, newest first, with its duration and keyframe count. Point at a row for its rename and delete buttons, or right-click it ([Section 2.4](#24-sequences)). | [`qt_sidebar.py:106`](flow_controller/ui/qt_sidebar.py#L106) |
| **Links** | state of the Alicat bus, the MEXA analyser, the LabVIEW UDP listener and the camera. Click a row to open the tab that manages it. | [`qt_sidebar.py:733`](flow_controller/ui/qt_sidebar.py#L733) |
| **Send and stop** | **Set all flows**, with the number of set-point fields not yet sent, above **Zero fuel** and **Zero all**. Each has its function key at its right-hand edge ([Section 2.3](#23-controls-and-safety)). | [`qt_main_window.py:519`](flow_controller/ui/qt_main_window.py#L519), [`qt_main_window.py:748`](flow_controller/ui/qt_main_window.py#L748) |

**Controller rows.** A row is shaded from its left edge by the flow as a share of the span of the
bar on the controller's card, with a mark on the lower edge at the set point the controller reports
([`qt_sidebar.py:356`](flow_controller/ui/qt_sidebar.py#L356)). The span is kept up to date while
the **Operation** tab is not showing
([`qt_operation_tab.py:1793`](flow_controller/ui/qt_operation_tab.py#L1793)). The field is the
card's own field: a number typed in either appears in both. Enter sends it by the card's route, so
MAX FLOW and the ramp apply ([Section 2.3](#23-controls-and-safety)). An amber edge means the number
has not been sent, and **Set all flows** counts it. A red edge means it is not a number
([`qt_sidebar.py:252`](flow_controller/ui/qt_sidebar.py#L252)).

**Look.** The window is frosted glass, in dark or light mode. The gear button in the first row
opens the appearance menu. **Dark** and **Light** choose the mode. **Opaque window** paints the
window in its own background colour, with nothing showing through. **Tint** is a slider, shown
while **Opaque window** is not ticked, for how much the frosted window hides of what is behind
it. The choices are kept in `ui_theme.json`
([`qt_config.py:317`](flow_controller/ui/qt_config.py#L317)). There are no other appearance
settings. A mode, or **Opaque window**, chosen while controllers are connected, or while
monitoring, logging or a sequence is running, is saved at once and applied when that stops
([`qt_main_window.py:991`](flow_controller/ui/qt_main_window.py#L991)). **Tint** is
applied as the slider is dragged, at any time
([`qt_main_window.py:964`](flow_controller/ui/qt_main_window.py#L964)).

Windows blurs what is behind the window, by one of two methods
([`qt_win_frame.py:207`](flow_controller/ui/qt_win_frame.py#L207)). Windows fixes the width of
each blur. The application asks for the widest one the build has.

| Windows | Method | Code |
| --- | --- | --- |
| 11, build 22621 or later | the acrylic system backdrop. Windows draws it as a flat colour while another window is in front. | [`qt_win_frame.py:260`](flow_controller/ui/qt_win_frame.py#L260) |
| 10 from build 17134, and 11 before build 22621 | the acrylic composition blur, with the window laying its own tint over it. On Windows 10 the plain composition blur replaces it while the window is dragged or resized, because a window with the acrylic blur trails behind the mouse there. | [`qt_win_frame.py:231`](flow_controller/ui/qt_win_frame.py#L231) |
| 10 before build 17134 | the plain composition blur, which is narrower | |

Both need **Transparency effects** switched on in Windows. Without it the window is opaque in the
same colours, **Opaque window** is ticked and cannot be changed, and there is no slider.

Because the width of the blur is fixed, there is no setting for it. **Tint** $s$, from 0 to 100,
sets the tint the window lays over the blur: dark in dark mode, pale in light mode, with alpha $a$
on a scale of 0 to 255 ([`qt_theme.py:148`](flow_controller/ui/qt_theme.py#L148)).

```math
a=a_0+(a_{100}-a_0)\frac{s}{100}
```

| Method | $a_0$ | $a_{100}$ | Before the slider is first moved |
| --- | --- | --- | --- |
| Acrylic system backdrop | 0 | 235 | $s=0$. Windows tints this backdrop itself, so the slider only adds to it. |
| Composition blur | 128 | 250 | $a=208$ in dark mode ($s=66$) and $a=200$ in light mode ($s=59$) |

The accent is one blue, `#bbd5da`, in both modes. It fills the button for the next step, such as
**Start Monitoring** and **Start Logging**, and marks a ticked box and a selected row. The fill is
pale, so the text on it is dark in both modes. Green marks a completed test and a controller that
is tracking its set point, in both modes.

| Mode | Accent fill | Selected row | Lines and ticked boxes | Code |
| --- | --- | --- | --- | --- |
| Dark | `#bbd5da` | `#27434a` | `#bbd5da` | [`qt_config.py:95`](flow_controller/ui/qt_config.py#L95) |
| Light | `#bbd5da` | `#dff1f1` | `#4f8591` | [`qt_config.py:184`](flow_controller/ui/qt_config.py#L184) |

The selected row in dark mode and the line tone in light mode are deeper shades of the same hue: a
row has bright text on it in dark mode, and the pale fill does not show as a one-pixel line on a
light background.

The three batch buttons at the foot of the sidebar each have a colour of their own.

| Button | Colour | Drawn as | Code |
| --- | --- | --- | --- |
| **Set all flows** | the accent blue | an outline while no field is waiting, the filled accent button once one is | [`qt_theme.py:482`](flow_controller/ui/qt_theme.py#L482) |
| **Zero fuel** | orange, `#ff8a1f` in dark mode and `#c2570c` in light mode | an outline | [`qt_theme.py:503`](flow_controller/ui/qt_theme.py#L503) |
| **Zero all** | pure red, `#ff0000`, used for nothing else | a filled block | [`qt_config.py:104`](flow_controller/ui/qt_config.py#L104) |

Each gas has one colour, used for its name, the bar on its card, the shading of its sidebar row
and its traces in the sequence editor.

| Gas | Dark | Light | Code |
| --- | --- | --- | --- |
| NH3 | `#c8553d` | `#c8553d` | [`qt_config.py:126`](flow_controller/ui/qt_config.py#L126), [`qt_config.py:213`](flow_controller/ui/qt_config.py#L213) |
| H2 | `#ffd5c2` | `#bd7f63` | |
| Air | `#588b8b` | `#447575` | |
| CH4 | `#f28f3b` | `#c9670f` | |

The light colours of H2, Air and CH4 are deeper shades of the dark ones, because a gas name is text
and the paler tones do not read on a light window.

**Motion.** Seven things are animated. Each moves or fades one small part of the window, so a
frame never has a whole page to repaint. The action itself always happens at once: the tab changes,
the set point is sent and the button takes its new state before anything has finished moving.
**Zero fuel** and **Zero all** are not animated.

| What | Motion | Time | Code |
| --- | --- | --- | --- |
| Tab highlight in the first row | slides to the tab just chosen | 180 ms | [`qt_motion.py:116`](flow_controller/ui/qt_motion.py#L116) |
| Menus, and the dialogs and message boxes the application builds itself | fade in | 150 ms | [`qt_motion.py:97`](flow_controller/ui/qt_motion.py#L97) |
| **Set all flows** | cross-fades between its outline and its filled look | 150 ms | [`qt_motion.py:190`](flow_controller/ui/qt_motion.py#L190), [`qt_main_window.py:769`](flow_controller/ui/qt_main_window.py#L769) |
| Set-point field just sent, on its card and in the sidebar | an accent edge, held for 250 ms and then faded out over 650 ms | 900 ms | [`qt_motion.py:320`](flow_controller/ui/qt_motion.py#L320), [`qt_widgets.py:946`](flow_controller/ui/qt_widgets.py#L946) |
| Mark beside **Scan A-Z** and beside the connection state | a ring turns while the scan or the connection is under way, then a tick is drawn. The scan's tick stays until the next scan; the connection's is shown for 1.6 s. A scan or connection that fails ends with no tick. | 900 ms a turn, 200 ms for the tick | [`qt_motion.py:340`](flow_controller/ui/qt_motion.py#L340), [`qt_connection_tab.py:784`](flow_controller/ui/qt_connection_tab.py#L784) |
| Card opening or closing | height | 160 ms | [`qt_widgets.py:362`](flow_controller/ui/qt_widgets.py#L362) |
| Panels folding for **Controller only view**, **Sequence** and **Plot controls** | width or height | 220 ms | [`qt_motion_panels.py:124`](flow_controller/ui/qt_motion_panels.py#L124) |

The standard question and error boxes (for example "Connection failed") and the file choosers are
drawn by Qt and Windows and open without a fade.

All seven follow the Windows setting **Animation effects** under Settings > Accessibility > Visual
effects, which is read each time something is about to move
([`qt_motion.py:42`](flow_controller/ui/qt_motion.py#L42)). With it off nothing moves: the highlight
jumps, windows open whole, the ring stands still and the tick is drawn complete.

**Layout.** Layout controls for the active tab are in the row under the first. Run status is along
the bottom, with the optimiser's progress while a test is running
([`qt_main_window.py:771`](flow_controller/ui/qt_main_window.py#L771)). **Controller only view** folds the
**Operation** tab's setup controls so only the controllers show, and **Sequence** and **Plot controls**
fold or reopen their panels. None of them stops acquisition or a running sequence. Drag a divider to resize, or double-click it to reset the split.
With a divider focused, the arrow keys resize by 10 pixels, or 50 with Shift
([`qt_motion_panels.py:407`](flow_controller/ui/qt_motion_panels.py#L407)), and Enter folds or
reopens the panel. **Reset layout** restores the default columns.

On the **Operation** tab, a cards column too narrow for a full controller row shows each
temperature under its pressure ([`qt_operation_tab.py:1768`](flow_controller/ui/qt_operation_tab.py#L1768)). A column
narrower than that scrolls sideways. **Controller only view** gives the cards the full width.

**Start and stop buttons.** Logging, camera live view, video, bulb exposures and the temporary MEXA
relay each use one button that shows the action available next. The video button tracks commands
sent from this application, not recording started on the camera body.

**Graphs.** History accumulates from the moment monitoring starts, whether or not a series is
plotted, up to 3,600 samples
([`graph_history.py:97`](flow_controller/core/graph_history.py#L97)). Leaving the tab stops
drawing and not acquisition. Zones can be reassigned after connection unless a CSV log is open. An
automatic axis is redrawn only when the data leave it or fill less than half of it, so a rising
trace does not rescale on every frame:

<table>
<tr>
<td>

```math
\begin{aligned}
&a_{lo}>d_{lo}\quad\text{or}\quad d_{hi}>a_{hi}
\\ &\text{or}\quad \frac{d_{hi}-d_{lo}}{a_{hi}-a_{lo}}<0.5
\end{aligned}
```

</td>
<td>

Code: [`graphing.py:126`](flow_controller/domain/graphing.py#L126) to [`graphing.py:131`](flow_controller/domain/graphing.py#L131).

<!-- code: flow_controller/domain/graphing.py:126-131 -->
```python
if data_low < current_low or data_high > current_high:
    return True
current_span = current_high - current_low
if current_span <= 0:
    return True
return (data_high - data_low) / current_span < shrink_ratio
```

</td>
</tr>
</table>

$[d_{lo},d_{hi}]$ is the range of the plotted data and $[a_{lo},a_{hi}]$ the current axis.

**Combustion card.** The card shows equivalence ratio, thermal input and inlet bulk velocity from
the live flows ([Section 3](#3-combustion-calculations)). Its menu sets the inlet as a circular
diameter or a direct area, the number of Stage 2 inlets, and the refresh interval in acquisition
passes, 1 by default
([`combustion_prefs.py:102`](flow_controller/core/combustion_prefs.py#L102)). Pausing the card
affects the display only. The log keeps its equivalence-ratio columns.

### 2.3 Controls and safety

These controls are available from every tab, at the foot of the sidebar: **Set all flows**, then
the two stops under it. The stops act at once, with no confirmation.

| Control | Key | Action | Code |
| --- | --- | --- | --- |
| **Set all flows** | F5 | show every set-point field beside the set point its controller reports, then queue them all on **Send** | [`qt_operation_tab.py:794`](flow_controller/ui/qt_operation_tab.py#L794) |
| **Zero fuel** | F9 | zero every assigned controller whose gas name, trimmed and ignoring case, is not `Air` | [`safety.py:30`](flow_controller/domain/safety.py#L30) |
| **Zero all** | F12 | zero every assigned controller | |

A key is a click on its button ([`qt_main_window.py:595`](flow_controller/ui/qt_main_window.py#L595)).
It works on every tab. It does nothing while the buttons are greyed out, and nothing while a
dialog is open: close the dialog first.

**Unsent set points.** A field is marked **NOT SENT** on its card, and counted on **Set all
flows**, when it has changed since it was last sent and its number $x$ differs from the set point
$s$ the controller reports. Targets the calculator writes into the fields count as changed. A
field that is not a number is marked too, and is left out of the send. With every field already
matching, **Set all flows** sends nothing and says so.

```math
|x-s| > 0.0005\ \mathrm{SLPM}
```

Code: [`qt_widgets.py:1025`](flow_controller/ui/qt_widgets.py#L1025).

<!-- code: flow_controller/ui/qt_widgets.py:1020-1025 -->
```python
if not self._touched:
    return False
typed = self.typed_setpoint()
if typed is None or self._held is None:
    return True
return abs(typed - self._held) > 5e-4
```

**Zero commands.** A zero outranks every other command for its units.

| Rule | Code |
| --- | --- |
| Queued set points for the zeroed units are discarded | [`session.py:2113`](flow_controller/core/session.py#L2113) |
| The units are locked while the zero is in progress | [`session.py:2024`](flow_controller/core/session.py#L2024) |
| A nonzero set point for a locked unit is refused when queued | [`session.py:1529`](flow_controller/core/session.py#L1529) |
| It is refused again immediately before the hardware write | [`session.py:1432`](flow_controller/core/session.py#L1432) |

A zero also cancels active ramps and sequence replay. It keeps the serial connection and monitoring
running so the result can be verified. Stopping monitoring or closing the application is not a
substitute for zeroing the rig.

**Serial worker.** One worker owns all hardware I/O. Typed set points, batch sends, ramps and
sequence replay pass through the same queue and interlocks. Zeroing with monitoring stopped uses
temporary connections on that worker. After 10 consecutive read timeouts from one unit, the
application treats the port as unresponsive and restarts monitoring
([`session.py:57`](flow_controller/core/session.py#L57),
[`session.py:1337`](flow_controller/core/session.py#L1337)). **Reconnect** closes and reopens the
connections and keeps assignments, history and confirmed set points.

**Controller settings.** The menu on a live controller card holds four settings.

| Setting | Effect | Code |
| --- | --- | --- |
| **FULL SCALE** | SLPM span of the card's bar. A display setting, not a hardware limit. `auto` or `0` gives an automatic span. | |
| **MAX FLOW** | Largest set point this application may command. Checked when a set point is queued and again before every hardware write. Lowering it below the last commanded value zeroes that controller. `none` removes it. | [`session.py:595`](flow_controller/core/session.py#L595), [`session.py:1519`](flow_controller/core/session.py#L1519), [`session.py:1426`](flow_controller/core/session.py#L1426), [`session.py:573`](flow_controller/core/session.py#L573) |
| **RAMP** | Rate limit $r$ in SLPM s<sup>−1</sup> for typed, batch, calculated and replayed set points. | [`session.py:677`](flow_controller/core/session.py#L677) |
| **OFF** | Disables ramping for that controller, including the 10 s minimum below. Every controller starts in this state. | [`session.py:623`](flow_controller/core/session.py#L623), [`session.py:672`](flow_controller/core/session.py#L672) |

With ramping on, a move of $\Delta q$ from $q_0$ takes $T$ seconds and is written as $n$ equal
steps. Pilot and air lines ([`roles.py:46`](flow_controller/domain/roles.py#L46)) take at least
10 s, with or without a declared rate.

```math
\begin{aligned}
T &= \frac{|\Delta q|}{r} && (0\ \text{with no rate declared})
\\ T &\leftarrow \max(T,\ 10\ \mathrm{s}) && \text{pilot and air lines}
\\ n &= \min\left(600,\ \left\lceil\frac{\max(T,\ 0.5)}{0.5}\right\rceil\right)
\\ q_k &= q_0+\Delta q\,\frac{k}{n},\qquad k=1,\ldots,n
\end{aligned}
```

Code: duration [`session.py:677`](flow_controller/core/session.py#L677), minimum [`session.py:679`](flow_controller/core/session.py#L679), steps [`session.py:2262`](flow_controller/core/session.py#L2262), value at each step [`ramps.py:29`](flow_controller/core/ramps.py#L29).

<!-- code: flow_controller/core/session.py:674-680,2261-2264; flow_controller/core/ramps.py:29 -->
```python
# session.py
seconds = 0.0
rate = self.ramp_rate_for(unit)
if rate:
    seconds = abs(float(journey)) / float(rate)
if key in roles.RAMP_KEYS:
    seconds = max(seconds, MANUAL_RAMP_S)
return seconds
...
duration = max(RAMP_STEP_S, float(seconds))
steps = min(MAX_RAMP_STEPS,
            max(1, math.ceil(duration / RAMP_STEP_S)))
interval = duration / steps

# ramps.py
return self.start + (self.target - self.start) * fraction
```

| Name in code | Value | Meaning |
| --- | --- | --- |
| `MANUAL_RAMP_S` | 10 s | shortest move on a pilot or air line with ramping on ([`session.py:98`](flow_controller/core/session.py#L98)) |
| `RAMP_STEP_S` | 0.5 s | nominal time between steps ([`session.py:103`](flow_controller/core/session.py#L103)) |
| `MAX_RAMP_STEPS` | 600 | most steps in one move ([`session.py:107`](flow_controller/core/session.py#L107)) |

With $T=0$ the set point is written as one step. To use a ramp, enter a rate and clear the red
**OFF** latch. The rate stays editable while OFF and takes effect once the latch is cleared.

### 2.4 Sequences

A sequence stores what the application was asked to do, as keyframes on one track per role. It
does not store the measured response of the rig.

**Record.**

1. Start monitoring.
2. Open the **Sequence** panel and click **Record**.
3. Send set points. Each command becomes a keyframe.
4. Stop recording. The file is saved as `.fcseq.json` under `Documents\Flow Controller\sequences`
   ([`session.py:119`](flow_controller/core/session.py#L119)).

**Edit.**

| Action | Effect |
| --- | --- |
| Drag a point | move it |
| Double-click empty space | add a point |
| Right-click a point | enter its exact time, value and transition |
| Shift-click, Ctrl-click | select a continuous group; add or remove one point |
| **Smooth selected**, **Smooth whole sequence** | set the selected, or all, transitions to smooth |
| **Slower**, **Speed up** | scale every track and marker by 1.2 per click ([`qt_sequence_panel.py:1132`](flow_controller/ui/qt_sequence_panel.py#L1132)) |

In **All tracks (overview)**, fuel set points use the left axis and air set points the right, so
the larger air range does not flatten the fuel traces.

A keyframe's transition sets the value $v(t)$ commanded between that keyframe $(t_a,v_a)$ and the
next $(t_b,v_b)$:

```math
\begin{aligned}
\tau &= \frac{t-t_a}{t_b-t_a}
\\ v &= v_a && \text{hold (step)}
\\ v &= v_a+(v_b-v_a)\,\tau && \text{linear}
\\ v &= v_a+(v_b-v_a)\,\tau^2(3-2\tau) && \text{smooth}
\end{aligned}
```

Code: [`sequence.py:207`](flow_controller/core/sequence.py#L207) to [`sequence.py:214`](flow_controller/core/sequence.py#L214).

<!-- code: flow_controller/core/sequence.py:207-208,213-214 -->
```python
fraction = (t - left.t) / (right.t - left.t)
if left.interp == SMOOTH:
    fraction = fraction * fraction * (3.0 - 2.0 * fraction)
return left.value + (right.value - left.value) * fraction
```

A smooth transition has zero slope at both keyframes and cannot overshoot either value.

**Replay.** Saved sequences are listed in the sidebar. Click a name to load it into the editor
without moving the rig. The play button beside it loads it and runs it once. While it runs, its
row shows the elapsed time and the button stops it. Point at a row for the pencil, which renames
the file, and the bin, which deletes it after confirmation
([`qt_sidebar.py:106`](flow_controller/ui/qt_sidebar.py#L106)). Right-clicking the row offers the same
actions. Neither is available on the row that is running. Replay uses
the current assignment, so a role recorded on controller `A`
can run on controller `D`, and it is refused when a required role is missing.

Before a replay starts, each measured flow $q$ is compared with its track's opening set point
$v(0)$. The operator must resolve or explicitly override any mismatch. With **Hold if flows lag**
on, the replay clock is held while any measured flow is further than the lag tolerance from its
commanded value.

```math
\begin{aligned}
|q-v(0)| &\le \max(0.05\ \mathrm{SLPM},\ 0.02\,S) && \text{opening check}
\\ |q-v(t)| &\le \max(0.05\ \mathrm{SLPM},\ 0.05\,S) && \text{lag tolerance}
\end{aligned}
```

Code: opening check [`sequence.py:568`](flow_controller/core/sequence.py#L568), lag tolerance [`sequence.py:1037`](flow_controller/core/sequence.py#L1037).

<!-- code: flow_controller/core/sequence.py:568-569,1037 -->
```python
allowed = max(float(floor), max(track.span, wanted) * float(tolerance))
if abs(actual - wanted) > allowed:
...
return max(self._floor, track.span * self._tolerance)
```

$S$ is the largest set point on the track.

| Name in code | Value | Meaning |
| --- | --- | --- |
| `START_TOLERANCE`, `START_FLOOR` | 2 %, 0.05 SLPM | opening check ([`sequence.py:83`](flow_controller/core/sequence.py#L83)) |
| `SETTLE_TOLERANCE`, `SETTLE_FLOOR` | 5 %, 0.05 SLPM | lag tolerance ([`sequence.py:90`](flow_controller/core/sequence.py#L90)) |
| `SETTLE_MAX_HOLD_S` | 30 s | longest single hold, after which the replay continues and says so ([`sequence.py:98`](flow_controller/core/sequence.py#L98)) |

- Linear and smooth transitions drawn in the sequence are always followed, including on
  controllers with ramping **OFF**. A hold transition is then written as a step.
- A repeat returns every line to its opening value using that controller's ramp settings. The
  clock of the next pass stays at zero until every line has arrived
  ([`sequence.py:865`](flow_controller/core/sequence.py#L865),
  [`session.py:2860`](flow_controller/core/session.py#L2860)).
- Zero commands, stopping monitoring and closing the application cancel a replay.

### 2.5 Logging and graphs

**Acquisition CSV.** The logger adds one row after each serial polling pass. The header is built
by [`csv_logger.py:75`](flow_controller/core/csv_logger.py#L75) and fixed when logging starts, so
assignments cannot change while the file is open.

| Columns | Contents |
| --- | --- |
| `timestamp` | time of the pass |
| one group per connected unit, named by gas, zone and unit | flow, set point, pressure, temperature, internal set-point error, first valve drive |
| `phi_stage1_live`, `phi_stage2_live`, `phi_global_live` | equivalence ratios of [Section 3.2](#32-stoichiometric-air-and-equivalence-ratio) |
| `mexa_` columns | the latest analyser record ([`csv_logger.py:35`](flow_controller/core/csv_logger.py#L35)), present whether or not the analyser is connected when logging starts |

A failed reading is left blank, never replaced with a stale value. Writes are line-buffered, and a
logging error is reported without stopping control. The default folder is
`Documents\Flow Controller` ([`session.py:124`](flow_controller/core/session.py#L124)).

One analyser value can span several flow rows. `mexa_new_sample=False` marks a repeat, not an
independent measurement. A stale, invalid or future-dated measurement leaves `mexa_no_ppm` and
`mexa_o2_percent` blank. Its values stay in `mexa_reported_no_ppm` and `mexa_reported_o2_percent`
with the reason in `mexa_quality`, and it is not a valid measurement or an optimiser input.

**Burner photo with each log.** Connect and select a camera on the **Camera** tab, choose its
photo folder, then enable **Take a burner photo when recording starts** under **Logging &
Acquisition** ([`recording_photo.py:78`](flow_controller/core/recording_photo.py#L78)). The option
is off by default and remembered. It also applies to logs started by LabVIEW. Capture is
asynchronous, so the photo is not a synchronisation mark for the first data row. A disconnected or
busy camera skips the photo, and a failed capture is reported while logging continues.

**Burner photo with each test.** With the same camera set up, tick **Burner photo** in the bar
under the lane on the **Bayesian Optimiser** tab
([`qt_optimiser.py:1303`](flow_controller/ui/qt_optimiser.py#L1303)). It is a separate option from
the photo with each log, off by default and remembered. One photo is then requested as each
measurement window begins: when **Start window** starts averaging, which is after the response
delay where one applies, or when the LabVIEW `log` command arrives
([`optimiser_controller.py:248`](flow_controller/core/optimiser_controller.py#L248)).

| Case | What happens |
| --- | --- |
| The photo is transferred while its test is still pending | Its file path and the two times, requested and saved, are stored with the test as `photo` ([`optimisation.py:504`](flow_controller/core/optimisation.py#L504)). The test's entry on the lane names the file, and the CSV export has `photo_file`, `photo_requested_at` and `photo_saved_at`. |
| No camera is selected, the camera is busy or it refuses the request | The photo is skipped and the reason is shown in the status line and the system log. The window continues. |
| The transfer fails, or is not confirmed within 60 s | The failure is reported. The window continues and the test has no photo. |
| The window is discarded | The photo is not kept with the test, and the next window asks for a new one. The file stays where the camera saved it. |
| The photo arrives after the test's result has been saved | It is not attached, because a saved test is not changed. The system log gives the file path. |
| A log and a window start within 2 s of each other, as a LabVIEW trigger does with both photo options on | One photo is taken and used for both ([`recording_photo.py:17`](flow_controller/core/recording_photo.py#L17)). |
| A window starts more than 2 s into the transfer of a log's photo | The window's photo is skipped. |

The campaign file stores the path, not the picture, so keep the photo folder with the campaign.
The photo arrives some seconds after it is requested, so it is not a synchronisation mark for
the first sample of the window.

**Graph-history export.** **Graphs > History & Export** writes the retained history of
every assigned controller, not only the plotted series. CSV is always available and `.xlsx` needs
`openpyxl`. The export takes a snapshot and writes it on a background thread
([`history_export.py:136`](flow_controller/core/history_export.py#L136)), so monitoring and graph
controls stay available. **Cancel export**
([`history_export.py:146`](flow_controller/core/history_export.py#L146)) or a failure leaves an
existing destination file intact. The export holds flow data only.

### 2.6 LabVIEW UDP trigger

The application listens for two UDP datagrams, read without regard to case
([`udp_listener.py:17`](flow_controller/core/udp_listener.py#L17),
[`udp_listener.py:122`](flow_controller/core/udp_listener.py#L122)).

| Datagram | Action | Code |
| --- | --- | --- |
| `log` | start a new timestamped acquisition log; refused while a log is open | [`session.py:3026`](flow_controller/core/session.py#L3026) |
| `stop` | close the active log; with an armed optimiser test, first complete the delayed NO collection ([Section 4.7](#47-no-response-time-and-window-timing)) | [`session.py:3028`](flow_controller/core/session.py#L3028) |

The listener starts on `127.0.0.1:5056` when the application opens
([`qt_main_window.py:216`](flow_controller/ui/qt_main_window.py#L216)). Its controls are under
**Operation > Logging & Acquisition**: **LabVIEW UDP host**, **LabVIEW UDP port**
and one button that changes between **Stop Listener** and **Start Listener**. A listener you have
stopped stays stopped. Rows are written only while monitoring is running.

### 2.7 MEXA analyser link

The **NO Analyser** tab receives the MEXA-584L stream from the bridge on the analyser PC.

| Route | Use | Guide |
| --- | --- | --- |
| **Wormhole (temporary hosting on this PC)** | both PCs connect outward on HTTPS/WSS 443; needs IT and data-transfer approval, because the provider can see the forwarded measurements | [Wormhole setup](docs/MEXA_QUICK_TUNNEL.md) |
| **Direct LAN** | a trusted, approved network; the backup route | [MEXA setup](docs/MEXA_SETUP.md) |

- **Save received MEXA logs on this PC** records a separate CSV and JSONL, including readings
  between flow polls. Live optimiser capture requires it
  ([Section 5.4](#54-one-test-step-by-step)).
- The bridge's own **Save CSV + raw logs on this PC** switch is independent and off by default.
- Network status is separate from analyser readiness. A connected stream can carry invalid
  measurements.
- The stream also carries CO, CO2, HC, AFR, lambda and optional channels, which the logs keep. The
  analyser's automotive AFR and lambda do not replace the flow-based phi of
  [Section 3.2](#32-stoichiometric-air-and-equivalence-ratio), and the optimiser uses only NO and O2.

## 3. Combustion calculations

The combustion card, the acquisition log, the staged calculator ([Section 2.1](#21-operating-modes))
and the optimiser ([Section 4](#4-bayesian-optimiser-theory)) all call the functions in this
section. Every flow is a reported volumetric flow in SLPM. All flows share one standard-volume
basis, so a ratio of two flows is a ratio of moles. Nothing here infers flame state or corrects
for chamber pressure, preheat, incomplete combustion or gas analysis.

### 3.1 Standard conditions and gas properties

Every SLPM is at Alicat's [default standard conditions](https://www.alicat.com/support/what-is-mass-flow/).
The densities are the [Alicat Gas Select 5.0](https://documents.alicat.com/specifications/Alicat_Preloaded-Gases-and-Properties_Rev0.pdf)
values on that basis.

| Quantity | Name in code | CH4 | H2 | NH3 | Air | Code |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| O2 demand $o_i$, mol per mol fuel | `O2_PER_FUEL` | 2.00 | 0.50 | 0.75 | none | [`combustion.py:46`](flow_controller/domain/combustion.py#L46) |
| Lower heating value $LHV_i$, MJ kg<sup>−1</sup> | `LHV_MJ_PER_KG` | 50.0 | 120.0 | 18.6 | none | [`gas_properties.py:24`](flow_controller/domain/gas_properties.py#L24) |
| Density $\rho_i$, kg m<sup>−3</sup> | `DENSITY_KG_PER_M3` | 0.65688 | 0.08235 | 0.70352 | 1.18402 | [`gas_properties.py:31`](flow_controller/domain/gas_properties.py#L31) |
| Thermal power $k_i$, kW per SLPM | `KW_PER_SLPM` | 0.547400 | 0.164700 | 0.218091 | none | [`combustion.py:65`](flow_controller/domain/combustion.py#L65) |

| Name in code | Value | Meaning |
| --- | --- | --- |
| `STANDARD_TEMPERATURE_C`, `STANDARD_PRESSURE_PSIA` | 25 °C, 14.696 psia | standard conditions for every SLPM ([`gas_properties.py:12`](flow_controller/domain/gas_properties.py#L12)) |
| `AIR_O2_FRACTION` | 0.209390 | O2 mole fraction $x_{O2,air}$ of [NIST dry air](https://tsapps.nist.gov/publication/get_pdf.cfm?pub_id=921756) ([`gas_properties.py:17`](flow_controller/domain/gas_properties.py#L17)) |

The power per SLPM follows from the density and the heating value:

<table>
<tr>
<td>

```math
k_i=\frac{\rho_i\,LHV_i}{60}
```

</td>
<td>

Code: [`combustion.py:65`](flow_controller/domain/combustion.py#L65).

<!-- code: flow_controller/domain/combustion.py:65-66 -->
```python
KW_PER_SLPM = {fuel: LHV_MJ_PER_KG[fuel] * DENSITY_KG_PER_M3[fuel] / 60.0
               for fuel in FUELS}
```

</td>
</tr>
</table>

A density or heating value quoted per Nm<sup>3</sup> at 0 °C must not be mixed with these. A
controller's calibration sheet overrides Alicat's default. If it states a different basis,
`gas_properties.py` must be changed to match.

### 3.2 Stoichiometric air and equivalence ratio

Stoichiometric air burns the fuel with no fuel or oxygen left over. The reaction model is
$CH_4+2O_2\rightarrow CO_2+2H_2O$, $2H_2+O_2\rightarrow2H_2O$ and
$4NH_3+3O_2\rightarrow2N_2+6H_2O$.

<table>
<tr>
<td>

```math
\dot V_{air,st}=\frac{\sum_io_i\dot V_i}{x_{O2,air}}
```

</td>
<td>

Code: oxygen sum [`combustion.py:104`](flow_controller/domain/combustion.py#L104), division by air O2 [`combustion.py:106`](flow_controller/domain/combustion.py#L106).

<!-- code: flow_controller/domain/combustion.py:104-106 -->
```python
oxygen = sum(O2_PER_FUEL[fuel] * flow
             for fuel, flow in normalise(fuels).items())
return oxygen / O2_IN_AIR
```

</td>
</tr>
</table>

The **equivalence ratio** compares that requirement with the air supplied, so $\phi>1$ is
fuel-rich.

<table>
<tr>
<td>

```math
\phi=\frac{\dot V_{air,st}}{\dot V_{air}}
```

</td>
<td>

Code: [`combustion.py:116`](flow_controller/domain/combustion.py#L116) to [`combustion.py:120`](flow_controller/domain/combustion.py#L120).

<!-- code: flow_controller/domain/combustion.py:116-120 -->
```python
air = _clean(air)
if air <= 0.0:
    return 0.0
need = stoich_air_for(fuels)
return need / air if need > 0.0 else 0.0
```

</td>
</tr>
</table>

| Symbol | Meaning |
| --- | --- |
| $\dot V_i$ | flow of fuel $i$, SLPM |
| $\dot V_{air,st}$ | stoichiometric air for those fuel flows, SLPM |
| $\dot V_{air}$ | air supplied, SLPM |

With no fuel or no air the result is 0, which the card shows as `--`. A missing, non-finite or
negative reading counts as zero flow ([`combustion.py:88`](flow_controller/domain/combustion.py#L88)).

In Staged mode the pilot fuel is added to Stage 1
([`session.py:1646`](flow_controller/core/session.py#L1646)), and the global ratio uses the fuel and air
of both stages ([`session.py:1628`](flow_controller/core/session.py#L1628)). In Standard mode all
assigned controllers are totalled by gas.

### 3.3 Thermal input

The thermal input, or firing rate, is the heat released by complete combustion on lower heating
values.

<table>
<tr>
<td>

```math
P=\sum_ik_i\dot V_i
```

</td>
<td>

Code: [`combustion.py:131`](flow_controller/domain/combustion.py#L131).

<!-- code: flow_controller/domain/combustion.py:131-132 -->
```python
return sum(KW_PER_SLPM[fuel] * flow
           for fuel, flow in normalise(fuels).items())
```

</td>
</tr>
</table>

$P$ is in kW. The flow targets of [Section 3.5](#35-flow-targets) use the same densities and
heating values, so the power recovered from a set of targets equals the power requested.

### 3.4 Bulk velocity

The bulk velocity is the cold-flow velocity of everything entering an inlet, at standard
conditions. It ignores preheat and chamber pressure, so it is not a hot-gas velocity.

<table>
<tr>
<td>

```math
\begin{aligned}
A &= \frac{\pi}{4}\left(\frac{D}{1000}\right)^2
\\ U &= \frac{\dot V_{tot}}{60\,000\,A}
\end{aligned}
```

</td>
<td>

Code: [`combustion.py:150`](flow_controller/domain/combustion.py#L150) to [`combustion.py:151`](flow_controller/domain/combustion.py#L151).

<!-- code: flow_controller/domain/combustion.py:150-151 -->
```python
area = math.pi * (diameter / 1000.0) ** 2 / 4.0        # m^2
return _clean(total_slpm) / 60000.0 / area             # (m^3/s) / m^2
```

</td>
</tr>
</table>

| Symbol | Meaning |
| --- | --- |
| $D$ | declared inlet diameter, mm |
| $A$ | inlet area, m<sup>2</sup> |
| $\dot V_{tot}$ | fuel, air and non-reacting gas through the inlet, SLPM ([`combustion.py:205`](flow_controller/domain/combustion.py#L205)) |
| 60 000 | converts L min<sup>−1</sup> to m<sup>3</sup> s<sup>−1</sup> |

The inlet can also be declared as an area in mm<sup>2</sup>, for a square or other shape. Stage 2
multiplies the area of one inlet by the declared number of identical inlets
([`session.py:1758`](flow_controller/core/session.py#L1758)). Both cases reach the equation above as
the diameter of a circle with the same total area
([`session.py:1759`](flow_controller/core/session.py#L1759)).

### 3.5 Flow targets

`auto_calc` turns a thermal input, a fuel blend and two equivalence ratios into six volumetric
targets in SLPM, one per controller role. The staged calculator and every optimiser suggestion
use it. A request is rejected unless $0<x_{H2}<1$, $0<s\le1$, $\phi_1,\phi_g>0$ and $P>0$
([`rql.py:41`](flow_controller/domain/rql.py#L41)).

| Symbol | Name in code | Meaning |
| --- | --- | --- |
| $P$ | `power_kw` | thermal input, kW |
| $x_{H2}$ | `h2_fraction` | H2 volume fraction of the NH3/H2 fuel |
| $\phi_1$ | `phi_stage1` | Stage 1 equivalence ratio |
| $\phi_g$ | `phi_global` | overall equivalence ratio |
| $s$ | `split_rich` | fraction of the fuel volume sent to Stage 1; fixed at 1 for a rich + quench-air assignment ([`rql.py:100`](flow_controller/domain/rql.py#L100)) |

**Fuel composition and heating value.** Volume fractions become mass fractions because the
heating values are per unit mass.

```math
\begin{aligned}
x_{NH3} &= 1-x_{H2}
\\ \rho_{mix} &= x_{NH3}\rho_{NH3}+x_{H2}\rho_{H2}
\\ y_i &= \frac{x_i\rho_i}{\rho_{mix}}
\\ LHV_{mix} &= y_{NH3}LHV_{NH3}+y_{H2}LHV_{H2}
\end{aligned}
```

Code: [`rql.py:103`](flow_controller/domain/rql.py#L103) to [`rql.py:112`](flow_controller/domain/rql.py#L112).

<!-- code: flow_controller/domain/rql.py:103-104,109-112 -->
```python
h2_frac = request.h2_fraction
nh3_frac = 1.0 - h2_frac
rho_mix = nh3_frac * DENSITY['NH3'] + h2_frac * DENSITY['H2']
m_nh3 = nh3_frac * DENSITY['NH3'] / rho_mix
m_h2 = h2_frac * DENSITY['H2'] / rho_mix
lhv_mix = m_nh3 * LHV_NH3 + m_h2 * LHV_H2
```

$x_i$ and $y_i$ are the volume and mass fractions of fuel $i$.

**Fuel flows.**

```math
\begin{aligned}
\dot m &= \frac{P}{1000\,LHV_{mix}}
\\ \dot V_{fuel} &= 60\,000\,\frac{\dot m}{\rho_{mix}}
\\ \dot V_{fuel,1} &= s\dot V_{fuel},\qquad \dot V_{fuel,2}=(1-s)\dot V_{fuel}
\\ \dot V_{NH3,j} &= x_{NH3}\dot V_{fuel,j},\qquad \dot V_{H2,j}=x_{H2}\dot V_{fuel,j}
\end{aligned}
```

Code: [`rql.py:114`](flow_controller/domain/rql.py#L114) to [`rql.py:122`](flow_controller/domain/rql.py#L122).

<!-- code: flow_controller/domain/rql.py:114-117,119-122 -->
```python
m_dot = request.power_kw / (lhv_mix * 1000.0)      # kg/s
v_total = m_dot / rho_mix * 60.0 * 1000.0          # SLPM
v_rich = v_total * split_rich
v_lean = v_total * (1.0 - split_rich)
nh3_rich = v_rich * nh3_frac
h2_rich = v_rich * h2_frac
nh3_lean = v_lean * nh3_frac
h2_lean = v_lean * h2_frac
```

| Symbol | Meaning |
| --- | --- |
| $\dot m$ | fuel mass flow, kg s<sup>−1</sup> |
| $j$ | stage, 1 or 2 |
| 1000, 60 000 | convert MJ to kJ, and m<sup>3</sup> s<sup>−1</sup> to L min<sup>−1</sup> |

**Air targets.** Applying $\phi_1$ to Stage 1 and $\phi_g$ to the whole burner, with
$\dot V_{air,st}$ from [Section 3.2](#32-stoichiometric-air-and-equivalence-ratio), gives the air
targets.

```math
\begin{aligned}
\dot V_{air,1} &= \frac{\dot V_{air,st}(\dot V_{NH3,1},\dot V_{H2,1})}{\phi_1}
\\ \dot V_{air,tot} &= \frac{\dot V_{air,st}(\dot V_{NH3},\dot V_{H2})}{\phi_g}
\\ \dot V_{air,2} &= \dot V_{air,tot}-\dot V_{air,1}
\end{aligned}
```

Code: [`rql.py:124`](flow_controller/domain/rql.py#L124) to [`rql.py:128`](flow_controller/domain/rql.py#L128).

<!-- code: flow_controller/domain/rql.py:124-128 -->
```python
air_stoich_rich = calc.stoich_air(nh3_rich, h2_rich)
air_stoich_total = calc.stoich_air(nh3_rich + nh3_lean, h2_rich + h2_lean)
air_rich = air_stoich_rich / request.phi_stage1
air_total = air_stoich_total / request.phi_global
air_lean = air_total - air_rich
```

A negative $\dot V_{air,2}$, which occurs when $\phi_1<s\phi_g$, is rejected with a message naming
the value to change ([`rql.py:130`](flow_controller/domain/rql.py#L130)).

## 4. Bayesian optimiser: theory

The optimiser searches for the operating point of a pilot-off NH3/H2 rich-quench-lean burner that
gives the lowest dry NO, corrected to a fixed dry-O2 reference. It suggests one test at a time. The
operator sets the flows, and the program checks the measurement before it joins the model. It runs
locally, with no API key or internet connection.

This section gives the method. [Section 5](#5-bayesian-optimiser-running-a-campaign) gives the
procedure and the saved records. The objective is NO, not total NOx, and pressure never enters the
search. A citation names the source of a method. It does not validate this burner, analyser or
implementation.

### 4.1 Campaign loop

A campaign searches for the operating point with the lowest corrected NO, one test at a time.

```mermaid
flowchart TD
    new["New campaign<br/>limits, fixed settings, plan"] --> ready{"Initial design<br/>complete?"}
    ready -- no --> fill["Space-filling point<br/>(Section 4.8)"]
    ready -- yes --> fit["Fit the model to every completed test<br/>(Section 4.9)"]
    fit --> score["Score every feasible candidate<br/>by noisy expected improvement<br/>(Section 4.10)"]
    score --> pick["Suggest the highest-scoring point"]
    fill --> targets
    pick --> targets["Operator loads the flow targets<br/>and sets the flows (Section 3.5)"]
    targets --> window["Measurement window<br/>flows, NO, O2, pressure<br/>(Sections 4.4 to 4.7)"]
    window --> save["Save corrected NO<br/>at the measured operating point"]
    save --> readout["Convergence readout and plan<br/>(Section 4.11)"]
    readout --> ready
```

*Figure 1. One campaign. The program computes every box except the two the operator carries out:
setting the flows and approving the result.*

Figure 1 shows the loop. The program suggests and records. It never sends a flow command, and
the operator applies every set point with the existing controls. Each test runs these steps:

1. Suggest a point. Until `initial_points` tests are complete, the point is space-filling
   ([Section 4.8](#48-initial-space-filling-design)). After that, a Gaussian process is fitted
   to corrected NO ([Section 4.9](#49-gaussian-process-model)), and the feasible candidate
   with the highest noisy expected improvement is chosen
   ([Section 4.10](#410-noisy-expected-improvement)).
   Code: [`bayesian.py:422`](flow_controller/domain/bayesian.py#L422).
2. Save the suggestion as a pending test. No flow changes.
   Code: [`optimisation.py:436`](flow_controller/core/optimisation.py#L436).
3. Fill the target fields with the flow targets of [Section 3.5](#35-flow-targets). No command
   is sent. Code: [`optimiser_controller.py:469`](flow_controller/core/optimiser_controller.py#L469).
4. The operator applies the targets. Once the flows settle, the program averages flows and NO
   over a window ([Section 4.7](#47-no-response-time-and-window-timing)).
5. Save the result. The program stores the measured point
   ([Section 4.4](#44-measured-operating-point)) and corrected NO
   ([Section 4.5](#45-corrected-no)). A test marked invalid stays on record but is left out of
   the model.
   Code: [`optimisation.py:607`](flow_controller/core/optimisation.py#L607).
6. Optionally read the pressure recordings of the saved tests, at any time
   ([Section 4.6](#46-pressure-responses)).
7. Recompute the convergence readout
   ([Section 4.11](#411-convergence-checks-and-campaign-plan)). Once the planned tests are
   complete, no suggestion is made until the plan is extended.
   Code: readout [`optimisation.py:295`](flow_controller/core/optimisation.py#L295), plan check [`optimiser_controller.py:402`](flow_controller/core/optimiser_controller.py#L402).

Maps fitted from the completed tests never change a suggestion
([Section 4.12](#412-response-maps)).

### 4.2 Search variables and limits

An **operating point** is one set of search-variable values for a single steady test.
`SearchConfig` holds the variables, their bounds $[l,h]$ and the fixed settings.

| Symbol | Name in code | Meaning | Unit | Bounds | Searched when |
| --- | --- | --- | --- | --- | --- |
| $x_{H2}$ | `h2_fraction` | H2 volume fraction of the NH3/H2 fuel | none | $0<l<h<1$ | always |
| $\phi_1$ | `phi_stage1` | Stage 1 equivalence ratio | none | $1\le l<h$ | always |
| $\phi_g$ | `phi_overall` | overall equivalence ratio | none | $0<l<h<1$ | always |
| $U_1$ | `bulk_velocity` | Stage 1 inlet bulk velocity ([Section 4.3](#43-bulk-velocity-as-the-throughput-variable)) | m s<sup>−1</sup> | $0<l<h$ | `throughput = "bulk_velocity"` |
| $P$ | `power_kw` | thermal input on lower heating value | kW | $0<l\le P_{nom}\le h$ | `optimise_power`, never with $U_1$ |
| $s$ | `split_rich` | fraction of fuel volume sent to Stage 1 | none | $0<l\le s_{nom}\le h\le1$ | `optimise_split` |

Coordinates follow the table order and skip unsearched rows, so the dimension $d$ is 3, 4 or 5.
An unsearched $P$ or $s$ takes its nominal value.

Code: bound checks [`bayesian.py:139`](flow_controller/domain/bayesian.py#L139), coordinate order [`bayesian.py:128`](flow_controller/domain/bayesian.py#L128).

Every model calculation uses coordinates normalised to the unit interval:

<table>
<tr>
<td>

```math
u_j=\frac{x_j-l_j}{h_j-l_j}
```

</td>
<td>

Code: bounds span [`bayesian.py:438`](flow_controller/domain/bayesian.py#L438), measured points normalised [`bayesian.py:494`](flow_controller/domain/bayesian.py#L494).

<!-- code: flow_controller/domain/bayesian.py:438,494 -->
```python
lower, span = bounds[:, 0], bounds[:, 1] - bounds[:, 0]
...
x = (np.array(observed) - lower) / span
```

</td>
</tr>
</table>

A candidate is feasible only if its six flow targets are finite and non-negative, and each is at
or below its controller's MAX FLOW. Bounds and ceilings are known constraints, not learned
flame-stability limits.

Code: finite non-negative targets [`bayesian.py:204`](flow_controller/domain/bayesian.py#L204), MAX FLOW ceilings [`bayesian.py:458`](flow_controller/domain/bayesian.py#L458).

| Name in code | Value | Meaning |
| --- | --- | --- |
| `initial_points` | $d+1$ to 100, default $2d$ | completed tests before the first model fit ([`bayesian.py:112`](flow_controller/domain/bayesian.py#L112)) |
| `inlet_area_mm2` | $0<A_1\le$ 3,141,592.6536 mm<sup>2</sup> (2 m bore) | Stage 1 inlet area, required for $U_1$ ([`bayesian.py:34`](flow_controller/domain/bayesian.py#L34)) |
| `split_rich` | default 1.0 | nominal Stage 1 fuel split |
| `reference_o2` | default 15.0 %, $0\le O_{2,ref}<20.9$ | reference O2 for corrected NO ([Section 4.5](#45-corrected-no)) |
| `window_seconds` | default 30 s, 5 to 3600 s | minimum averaging duration $W$ ([`bayesian.py:99`](flow_controller/domain/bayesian.py#L99)) |

### 4.3 Bulk velocity as the throughput variable

$U_1$ is the bulk velocity of [Section 3.4](#34-bulk-velocity) at the Stage 1 inlet with the pilot
off. A campaign can search it in place of thermal input.

```math
U_1=\frac{\dot V_{NH3,1}+\dot V_{H2,1}+\dot V_{air,1}}{60\,000\times A_1\times10^{-6}}
```

Code: bulk velocity [`rql.py:64`](flow_controller/domain/rql.py#L64).

<!-- code: flow_controller/domain/rql.py:64 -->
```python
return total / 60000.0 / (float(area_mm2) * 1e-6)       # (m^3/s) / m^2
```

$A_1$ is the Stage 1 inlet area in mm<sup>2</sup>, and the flows are in SLPM.

A requested $U_1$ is converted to the thermal input that produces it. That $P$ then goes through
the unchanged equations of [Section 3.5](#35-flow-targets).

```math
\begin{aligned}
a_1 &= \frac{0.75\,x_{NH3}+0.50\,x_{H2}}{x_{O2,air}\,\phi_1}
\\ \dot V_{fuel,1} &= \frac{60\,000\,U_1A_1\times10^{-6}}{1+a_1}
\\ \dot V_{fuel} &= \frac{\dot V_{fuel,1}}{s}
\\ P &= \dot V_{fuel}\left(x_{NH3}k_{NH3}+x_{H2}k_{H2}\right)
\end{aligned}
```

Code: [`rql.py:82`](flow_controller/domain/rql.py#L82) to [`rql.py:86`](flow_controller/domain/rql.py#L86), called by `SearchConfig.values` [`bayesian.py:170`](flow_controller/domain/bayesian.py#L170).

<!-- code: flow_controller/domain/rql.py:82-87 -->
```python
stage1_total = velocity_m_s * area_mm2 * 1e-6 * 60000.0          # SLPM
air_per_fuel = calc.stoich_air(nh3_frac, h2_fraction) / phi_stage1
fuel_stage1 = stage1_total / (1.0 + air_per_fuel)                # SLPM
fuel_total = fuel_stage1 / split_rich
return calc.power_kw({'NH3': fuel_total * nh3_frac,
                      'H2': fuel_total * h2_fraction})
```

| Symbol | Meaning |
| --- | --- |
| $a_1$ | Stage 1 air per unit volume of Stage 1 fuel |
| $k_i$ | thermal power per SLPM of fuel $i$ ([Section 3.1](#31-standard-conditions-and-gas-properties)) |

Targets, flow ceilings, records and maps all see the same derived power. $P$ rises in proportion
to $U_1$. It also rises with $\phi_1$, because a richer Stage 1 carries less air per unit fuel
through the same inlet. $\phi_g$ only sets the Stage 2 air and does not change $P$.

### 4.4 Measured operating point

The model is trained on the operating point reconstructed from the measured flows, not on the
requested point. In every fresh pass of a window, each flow $q$ and its reported set point must
stay within this tolerance of the target, or the window is discarded:

```math
|q-q_{target}|\le\max(0.05\ \mathrm{SLPM},\ 0.03\,q_{target})
```

Code: `FLOW_ABS_TOL` and `FLOW_REL_TOL` applied [`optimisation.py:1597`](flow_controller/core/optimisation.py#L1597).

<!-- code: flow_controller/core/optimisation.py:1597 -->
```python
if abs(value - target) > max(FLOW_ABS_TOL, FLOW_REL_TOL * target):
```

Each flow is averaged arithmetically over at least three passes
([`optimisation.py:1616`](flow_controller/core/optimisation.py#L1616)). The measured
coordinates follow from the means $\bar V$, with $\dot V_{air,st}$ from
[Section 3.2](#32-stoichiometric-air-and-equivalence-ratio) and $k_i$ from
[Section 3.1](#31-standard-conditions-and-gas-properties).

```math
\begin{aligned}
x_{H2,obs} &= \frac{\bar V_{H2}}{\bar V_{NH3}+\bar V_{H2}}
\\ \phi_{1,obs} &= \frac{\dot V_{air,st}(\bar V_{NH3,1},\bar V_{H2,1})}{\bar V_{air,1}}
\\ \phi_{g,obs} &= \frac{\dot V_{air,st}(\bar V_{NH3},\bar V_{H2})}{\bar V_{air,1}+\bar V_{air,2}}
\\ P_{obs} &= \sum_ik_i\bar V_i
\\ s_{obs} &= \frac{\bar V_{NH3,1}+\bar V_{H2,1}}{\bar V_{NH3}+\bar V_{H2}}
\end{aligned}
```

Code: [`optimisation.py:1327`](flow_controller/core/optimisation.py#L1327) to [`optimisation.py:1330`](flow_controller/core/optimisation.py#L1330), split [`optimisation.py:1340`](flow_controller/core/optimisation.py#L1340).

<!-- code: flow_controller/core/optimisation.py:1327-1330,1340 -->
```python
point = [h2 / (nh3 + h2),
         calc.phi(flows["nh3_rich"], flows["h2_rich"], flows["rich_air"]),
         calc.phi(nh3, h2, flows["rich_air"] + flows["lean_air"])]
return point, calc.power_kw({"NH3": nh3, "H2": h2})
...
return rich / (rich + lean)
```

$\bar V_{NH3}$ and $\bar V_{H2}$ without a stage subscript are sums over both stages.

In a bulk-velocity campaign, $U_{1,obs}$ is the $U_1$ equation of
[Section 4.3](#43-bulk-velocity-as-the-throughput-variable) applied to the means
([`bayesian.py:188`](flow_controller/domain/bayesian.py#L188)).
`SearchConfig.observed_vector` orders the coordinates as in
[Section 4.2](#42-search-variables-and-limits).

A window is rejected if a measured coordinate lies outside the campaign bounds
([`optimisation.py:1406`](flow_controller/core/optimisation.py#L1406)).
With a fixed thermal input, it is also rejected if $P_{obs}$ differs from the nominal $P$ by more
than 3 % ([`optimisation.py:1380`](flow_controller/core/optimisation.py#L1380)).
An imported test ([Section 5.7](#57-importing-earlier-tests)) is placed by the same calculation
and clipped to the bounds ([`optimisation.py:629`](flow_controller/core/optimisation.py#L629)).

### 4.5 Corrected NO

The objective is the dry NO concentration corrected to a reference oxygen level.

```math
\begin{aligned}
F &= \frac{20.9-O_{2,ref}}{20.9-O_{2,meas}}
\\ NO_{corr} &= NO_{raw}\,F,\qquad \sigma_{corr}=\sigma_{NO}\,F
\end{aligned}
```

Code: correction factor [`bayesian.py:317`](flow_controller/domain/bayesian.py#L317), applied to NO and SEM [`bayesian.py:321`](flow_controller/domain/bayesian.py#L321).

<!-- code: flow_controller/domain/bayesian.py:317,321 -->
```python
factor = (AIR_O2 - reference) / (AIR_O2 - oxygen)
...
return no * factor, None if sem is None else sem * factor
```

| Symbol | Meaning |
| --- | --- |
| $NO_{raw}$ | uncorrected dry NO averaged over the window, ppm |
| $O_{2,meas}$ | dry O2 averaged over the same window, volume % |
| $O_{2,ref}$ | `reference_o2`, volume % |
| $\sigma_{NO}$ | optional **standard error of the mean (SEM)** of $NO_{raw}$, ppm |

| Name in code | Value | Meaning |
| --- | --- | --- |
| `O2_CORRECTION_AIR_PERCENT` | 20.9 % | [EPA reporting convention](https://www.epa.gov/sites/default/files/2017-09/documents/10-6200.pdf), separate from the physical 20.9390 % of [Section 3.1](#31-standard-conditions-and-gas-properties) ([`gas_properties.py:22`](flow_controller/domain/gas_properties.py#L22)) |
| NO range | 0 to 5000 ppm | MEXA-584L range ([`bayesian.py:313`](flow_controller/domain/bayesian.py#L313)) |
| O2 range | $0\le O_2<20.9$ % | measured and reference O2 ([`bayesian.py:315`](flow_controller/domain/bayesian.py#L315)) |

Only a manually entered NO carries an SEM. A live MEXA result has none
([`optimisation.py:1571`](flow_controller/core/optimisation.py#L1571)).
O2 uncertainty and analyser bias are not propagated.

The objective is NO, not total NOx, NO2, N2O or NH3 slip. The correction and the need to state
basis and species follow Baukal and Eleazer [[R1](#ref-r1)]. The correction stops raw ppm being
lowered merely by adding air. Enter uncorrected readings only. Close to 20.9 % O2 the factor
amplifies measurement error.

### 4.6 Pressure responses

A test can carry a pressure result from one or two transducers, recorded for the maps of
[Section 4.12](#412-response-maps). Pressure never enters the search, so the recordings are read
after the tests are saved ([Section 5.6](#56-maps-tab)). During a test the program only checks that
the recording exists.

Raw samples are calibrated, and the mean of the whole record is removed:

<table>
<tr>
<td>

```math
\begin{aligned}
p_i &= a\,r_i+b
\\ p'_i &= p_i-\bar p
\end{aligned}
```

</td>
<td>

Code: calibration [`pressure.py:414`](flow_controller/domain/pressure.py#L414), mean removal [`pressure.py:415`](flow_controller/domain/pressure.py#L415).

<!-- code: flow_controller/domain/pressure.py:414-415 -->
```python
    pressure = samples * scale + offset
pressure -= pressure.mean()
```

</td>
</tr>
</table>

| Symbol | Meaning |
| --- | --- |
| $r_i$ | raw sample $i$, $i=1\ldots N$ |
| $a$ | calibration scale, Pa per unit |
| $b$ | calibration offset, Pa |

Two responses are saved for each transducer, the second with its frequency:

```math
\begin{aligned}
p_{rms} &= \sqrt{\frac1N\sum_{i=1}^{N}\left(p'_i\right)^2}
\\ A_{dom} &= \sqrt{S_{k^{\ast}}},\qquad k^{\ast}=\arg\max_{f_{lo}\le f_k\le f_{hi}}S_k
\end{aligned}
```

<!-- code: flow_controller/domain/pressure.py:424,427,443 -->
```python
index = int(indices[np.argmax(spectrum[indices])])
peak = max(abs(float(pressure.min())), abs(float(pressure.max())))
...
rms = peak * math.sqrt(total_sq / len(pressure))
```

| Symbol | Key in the record | What it is | Code |
| --- | --- | --- | --- |
| $p_{rms}$ | `rms_pa` | RMS of $p'$, computed as `peak` × RMS($p'$/`peak`) to avoid overflow, where `peak` is the largest excursion from the mean | [`pressure.py:443`](flow_controller/domain/pressure.py#L443) |
| $A_{dom}$, $f_{k^{\ast}}$ | `dominant_amplitude_pa`, `dominant_frequency_hz` | strongest in-band spectrum bin, Pa RMS, and its frequency | [`pressure.py:424`](flow_controller/domain/pressure.py#L424) |

$S_k$ is the Welch power spectrum in Pa<sup>2</sup> at frequency $f_k$. It averages the one-sided
periodograms of segments of $L$ samples overlapping by $L_o$. Each segment has its mean removed,
is multiplied by a periodic flattop window $w_n$ and is scaled by $(\sum_nw_n)^{-2}$
([`pressure.py:393`](flow_controller/domain/pressure.py#L393)).
The band $[f_{lo},f_{hi}]$ limits only the bin search and does not filter $p_{rms}$.

The optional `rms_window_sd_pa` is the population standard deviation of $p_{rms}$ over
$\lfloor N/L\rfloor$ non-overlapping segments, zero with fewer than two
([`pressure.py:445`](flow_controller/domain/pressure.py#L445)). It is
not a standard error.

| Name in code | Default | Meaning |
| --- | --- | --- |
| `segment_samples` | 4096 | Welch segment length $L$ ([`tdms_capture.py:76`](flow_controller/domain/tdms_capture.py#L76)) |
| `overlap_samples` | 2048 | segment overlap $L_o$ ([`tdms_capture.py:77`](flow_controller/domain/tdms_capture.py#L77)) |
| `band_low_hz`, `band_high_hz` | 0 Hz, Nyquist | band $[f_{lo},f_{hi}]$ |
| `min_recording_s` | 1 s | shortest accepted recording ([`tdms_capture.py:68`](flow_controller/domain/tdms_capture.py#L68)) |

### 4.7 NO response time and window timing

The **NO response-time test** ([Section 5.5](#55-no-response-time-test)) steps the burner from
condition A to condition B and times the change in the streamed MEXA NO channel (ppm, not NOx).
It measures the whole path of flow transition, burner, sample line, analyser and acquisition
[[R2](#ref-r2), [R3](#ref-r3)], not the analyser alone. It sets the delay $d$ of later windows.

#### Step-response equations

**1. Window statistics.** For $n$ accepted samples at times $t_i$ (s) with NO $y_i$ (ppm), the
detector computes the mean, the sample standard deviation and the least-squares slope.

<table>
<tr>
<td>

```math
\begin{aligned}
\bar y &= \frac1n\sum_iy_i
\\ s &= \sqrt{\frac{1}{n-1}\sum_i(y_i-\bar y)^2}
\\ m &= \frac{\sum_i(t_i-\bar t)(y_i-\bar y)}{\sum_i(t_i-\bar t)^2}
\end{aligned}
```

</td>
<td>

Code: mean [`analyser_response.py:163`](flow_controller/domain/analyser_response.py#L163), standard deviation [`analyser_response.py:164`](flow_controller/domain/analyser_response.py#L164), slope [`analyser_response.py:167`](flow_controller/domain/analyser_response.py#L167).

<!-- code: flow_controller/domain/analyser_response.py:163-164,167-169 -->
```python
mean = statistics.fmean(values)
sd = statistics.stdev(values) if len(values) >= 2 else 0.0
...
slope = (sum((time - time_mean) * (value - mean)
             for time, value in zip(times, values)) / denominator
         if denominator else 0.0)
```

</td>
</tr>
</table>

The slope $m$ is in ppm s<sup>−1</sup>. $T$ denotes the time span of a window.

**2. Baseline A is ready.** Baseline A holds the samples of the last 30 s. It is ready when all
three conditions hold:

```math
\begin{aligned}
n_A &\ge 6
\\ T_A &\ge 15\ \mathrm{s}
\\ |m_A|\,T_A &\le \max\bigl(1,\ 0.02\max(|\bar y_A|,10)\bigr)\ \mathrm{ppm}
\end{aligned}
```

Code: drift test [`analyser_response.py:333`](flow_controller/domain/analyser_response.py#L333).

<!-- code: flow_controller/domain/analyser_response.py:333 -->
```python
stable = abs(metrics.slope_ppm_per_s) * metrics.span_s <= drift_band
```

**3. Departure and change time.** B is commanded at $t_{cmd}$. A sample departs when it lies
beyond $\bar y_A+D_A$ or below $\bar y_A-D_A$. The change time $t_c$ is the first of three
consecutive departing samples on the same side.

```math
D_A=\max\bigl(2,\ 4s_A,\ 0.02\max(|\bar y_A|,10)\bigr)\ \mathrm{ppm}
```

Code: threshold [`analyser_response.py:231`](flow_controller/domain/analyser_response.py#L231), change time [`analyser_response.py:356`](flow_controller/domain/analyser_response.py#L356).

<!-- code: flow_controller/domain/analyser_response.py:229-234,356 -->
```python
return max(
    c.departure_abs_ppm,
    c.departure_sd_multiplier * self._baseline.sd_ppm,
    c.departure_rel * max(abs(self._baseline.mean_ppm),
                          c.relative_mean_floor_ppm),
)
...
self._change_at = self._departure_streak[0].timestamp_s
```

**4. Final plateau B and crossing times.** Window B holds the samples of the last 20 s, with
$n_B\ge6$ and $T_B\ge20$ s. It is tested only after all B flows and set points have stayed within
the tolerance of [Section 4.4](#44-measured-operating-point) for 3 s.

```math
\begin{aligned}
\Delta &= \bar y_B-\bar y_A,\qquad |\Delta|\ge D_A
\\ |m_B|\,T_B &\le \max(1.5,\ 0.05|\Delta|)\ \mathrm{ppm}
\\ s_B &\le \max(1,\ 0.05|\Delta|)\ \mathrm{ppm}
\\ y_p &= \bar y_A+p\Delta,\qquad p\in\{0.1,0.5,0.9\}
\\ t_{10\text{-}90} &= t_{90}-t_{10}
\end{aligned}
```

Code: amplitude [`analyser_response.py:372`](flow_controller/domain/analyser_response.py#L372), drift test [`analyser_response.py:385`](flow_controller/domain/analyser_response.py#L385), SD test [`analyser_response.py:387`](flow_controller/domain/analyser_response.py#L387), crossing level [`analyser_response.py:435`](flow_controller/domain/analyser_response.py#L435), rise time [`analyser_response.py:403`](flow_controller/domain/analyser_response.py#L403).

<!-- code: flow_controller/domain/analyser_response.py:372,385,387,403-404,435 -->
```python
amplitude = final.mean_ppm - self._baseline.mean_ppm
...
if abs(final.slope_ppm_per_s) * final.span_s > drift_band:
...
if final.sd_ppm > sd_band:
...
rise = (elapsed[2] - elapsed[0]
        if elapsed[0] is not None and elapsed[2] is not None else None)
...
target = self._baseline.mean_ppm + fraction * amplitude
```

- $\Delta$ is the signed amplitude. It must have the sign of the departure.
- The stability onset $t_s$ is the first sample of the accepted window B.
- $t_{10}$, $t_{50}$ and $t_{90}$ run from $t_{cmd}$ to the first of three consecutive samples at
  or past $y_{0.1}$, $y_{0.5}$ and $y_{0.9}$.

ISO 8178-1 uses the same points for a gas step at the probe [[R12](#ref-r12)]. This test steps
the burner, so it is not an ISO 8178-1 test.

**5. Recommended delay.** With $\lceil z\rceil_5$ meaning $z$ rounded up to a multiple of 5 s:

```math
d=\min\Bigl(3600,\ \max\bigl(5,\ \bigl\lceil1.25\max\bigl(\max(0,t_s-t_f),\ \delta t\bigr)\bigr\rceil_5\bigr)\Bigr)\ \mathrm{s}
```

Code: settled-flow time [`analyser_response_controller.py:320`](flow_controller/core/analyser_response_controller.py#L320), sample interval [`analyser_response.py:398`](flow_controller/domain/analyser_response.py#L398), delay [`analyser_response.py:130`](flow_controller/domain/analyser_response.py#L130) to [`analyser_response.py:136`](flow_controller/domain/analyser_response.py#L136).

<!-- code: flow_controller/core/analyser_response_controller.py:320; flow_controller/domain/analyser_response.py:130-139,398 -->
```python
# analyser_response_controller.py
self.flow_reached_at = self._flow_hold_started

# analyser_response.py
flow_to_stable = max(0.0, self.stable_window_start - value)
raw = self.criteria.recommendation_factor * max(
    flow_to_stable, self.sample_resolution_s
)
quantum = self.criteria.recommendation_quantum_s
rounded = math.ceil(raw / quantum) * quantum
recommended = min(
    self.criteria.recommendation_max_s,
    max(self.criteria.recommendation_min_s, rounded),
)
...
resolution = statistics.median(intervals) if intervals else 0.0
```

| Symbol | Meaning |
| --- | --- |
| $t_f$ | start of the 3 s settled-flow hold |
| $\delta t$ | median interval between accepted samples |

| Quantity | `ResponseCriteria` field | Value |
| --- | --- | --- |
| baseline window | `baseline_window_s` | 30 s |
| baseline minimum samples | `baseline_min_samples` | 6 |
| baseline minimum span | `baseline_min_span_s` | 15 s |
| baseline drift, absolute | `baseline_drift_abs_ppm` | 1 ppm |
| baseline drift, relative | `baseline_drift_rel` | 2 % |
| floor on $\lvert\bar y_A\rvert$ in relative terms | `relative_mean_floor_ppm` | 10 ppm |
| departure, absolute | `departure_abs_ppm` | 2 ppm |
| departure, multiple of $s_A$ | `departure_sd_multiplier` | 4 |
| departure, relative | `departure_rel` | 2 % |
| consecutive samples for departure and crossings | `departure_samples` | 3 |
| final window | `stable_window_s` | 20 s |
| final minimum samples | `stable_min_samples` | 6 |
| plateau drift, absolute and relative | `stable_drift_abs_ppm`, `stable_drift_rel_amplitude` | 1.5 ppm, 5 % |
| plateau SD, absolute and relative | `stable_sd_abs_ppm`, `stable_sd_rel_amplitude` | 1 ppm, 5 % |
| settled-flow hold | none (`FLOW_STABLE_HOLD_S`) | 3 s |
| largest sample gap | `max_gap_s` | 5 s |
| run timeout | `timeout_s` | 900 s |
| sample cap | `max_samples` | 4000 |
| delay margin | `recommendation_factor` | 1.25 |
| delay rounding | `recommendation_quantum_s` | 5 s |
| delay bounds | `recommendation_min_s`, `recommendation_max_s` | 5 s, 3600 s |

A run fails on a larger sample gap, after the timeout or at the sample cap. These thresholds are
local engineering choices.

#### Window timing

![Figure 2. Timing of the flow, pressure and NO intervals for the two ways of starting a window.](docs/figures/window-timing.svg)

*Figure 2. Where the averaging intervals sit. d is the response delay of the selected response-time run and W is the campaign's measurement window.*

$d$ is the delay of the campaign's selected response run. It is zero with no selection and with
manual NO entry ([`optimisation.py:418`](flow_controller/core/optimisation.py#L418)).
$W$ is `window_seconds`. Both are fixed before the test starts.

A start is accepted only when every flow is within tolerance. So $d$ counts from a settled-flow
moment, as $t_s-t_f$ did.

With the **Start window** button (Figure 2a), the delay $d$ runs from the button press while the
program checks flows and MEXA freshness. Flow and NO are then averaged together over the same
interval, which the operator ends after at least $W$.

Code: delay wait [`optimiser_controller.py:1004`](flow_controller/core/optimiser_controller.py#L1004).

With the LabVIEW triggers (Figure 2b), the program runs these steps:

1. `log` arrives at $t_0$. Flow averaging and the pressure recording start. The NO window start
   is fixed at $t_0+d$.
   Code: [`optimiser_controller.py:629`](flow_controller/core/optimiser_controller.py#L629).
2. `stop` arrives at $t_1$ and the pressure recording ends. LabVIEW sets $t_1-t_0$ (at least
   `min_recording_s`). The burner must hold the condition through a tail of at least
   $\max(d,\ t_0+d+W-t_1)$.
   Code: [`optimiser_controller.py:642`](flow_controller/core/optimiser_controller.py#L642).
3. The window finishes at the first flow pass $t_e$ with $t_e\ge\max(t_1+d,\ t_0+d+W)$,
   $t_e-t_0\ge W$ and at least three MEXA samples in $[t_0+d,t_e]$ spanning $W$. $t_e$ is
   measured, because it depends on when samples arrive.
   Code: [`optimiser_controller.py:660`](flow_controller/core/optimiser_controller.py#L660).
4. The flow average covers $[t_0,t_e]$, and the NO average (with O2) covers $[t_0+d,t_e]$.
   Code: [`optimiser_controller.py:1071`](flow_controller/core/optimiser_controller.py#L1071).
5. The pressure (TDMS) file is matched to $[t_0,t_1]$ within 2 s.
   Code: [`tdms_capture.py:262`](flow_controller/domain/tdms_capture.py#L262).

For example, a 2 s recording with $d=10$ s and $W=30$ s gives $t_e\ge t_0+40$ s, 38 s after
`stop`. A capture longer than one hour is discarded
([`optimiser_controller.py:1048`](flow_controller/core/optimiser_controller.py#L1048)).

### 4.8 Initial space-filling design

Until $n_{init}$ tests are complete, the program has too few results to fit a model. It spreads the
first tests over the search box instead, picking each one from a pool of candidate points. The
branch that applies this rule is [`bayesian.py:486`](flow_controller/domain/bayesian.py#L486).

Every candidate is held in normalised coordinates and converted to physical units when needed:

<table>
<tr>
<td>

```math
x_j=l_j+u_j\,(h_j-l_j)
```

</td>
<td>

Code: bound arrays [`bayesian.py:438`](flow_controller/domain/bayesian.py#L438), conversion [`bayesian.py:458`](flow_controller/domain/bayesian.py#L458).

<!-- code: flow_controller/domain/bayesian.py:438,458 -->
```python
lower, span = bounds[:, 0], bounds[:, 1] - bounds[:, 0]
...
feasible_mask = config.targets_batch(lower + pool * span, limits=limits or {},
```

</td>
</tr>
</table>

- $u_j\in[0,1]$: normalised coordinate of variable $j$.
- $l_j$, $h_j$: lower and upper bound of variable $j$ ([Section 4.2](#42-search-variables-and-limits)).

The pool starts as a scrambled Sobol sequence, a set of points spread evenly over the box
[[R4](#ref-r4)], [[R5](#ref-r5)]. Once any test is complete, 128 local points are added around the
completed test with the lowest corrected NO.

```math
\begin{aligned}
N_S &= 2^{\lceil\log_2 n_{pool}\rceil}
\\ u_k^{loc} &= \mathrm{clip}_{[0,1]}\left(u_{best}+0.08\,\xi_k\right),\qquad k=1,\ldots,128
\end{aligned}
```

- $N_S$: number of Sobol points; $n_{pool}$: configured pool size.
- $u_{best}$: normalised requested point of the completed test with the lowest corrected NO.
- $\xi_k\sim\mathcal N(0,I_d)$: a standard normal vector in $d$ dimensions.

Code: Sobol pool [`bayesian.py:439`](flow_controller/domain/bayesian.py#L439) to [`bayesian.py:440`](flow_controller/domain/bayesian.py#L440), best test [`bayesian.py:444`](flow_controller/domain/bayesian.py#L444), local points [`bayesian.py:447`](flow_controller/domain/bayesian.py#L447).

<!-- code: flow_controller/domain/bayesian.py:439-440,444,446-447 -->
```python
pool = qmc.Sobol(dimensions, scramble=True, seed=seed).random_base2(
    int(math.ceil(math.log2(pool_size))))
...
best = min(completed, key=lambda t: t["result"]["corrected_no"])
...
pool = np.vstack((pool, np.clip(
    centre + rng.normal(0, .08, (128, dimensions)), 0, 1)))
```

The seed is $1729+n_t$, where $n_t$ is the number of trials, so each suggestion draws a new pool
([`optimiser_controller.py:76`](flow_controller/core/optimiser_controller.py#L76)).

A candidate is then dropped if it repeats a tried point or if any of its flow targets would exceed
the ceiling of the controller that delivers it. Tried points include invalid tests, so an invalid
location is not offered again, but an invalid test never enters the model.

```math
\begin{aligned}
\min_{v\in T}\lVert u-v\rVert_2 &> 10^{-4}
\\ Q_r\big(x(u)\big) &\le Q_r^{max}\quad\text{for every role } r \text{ with a ceiling}
\end{aligned}
```

- $T$: normalised requested points of all trials, of any status.
- $Q_r$: flow target of role $r$ ([Section 3.5](#35-flow-targets)); $Q_r^{max}$: its ceiling.
- $\mathcal F$: the candidates that pass both tests, called the feasible pool.

Code: tried points [`bayesian.py:449`](flow_controller/domain/bayesian.py#L449), repeat filter [`bayesian.py:455`](flow_controller/domain/bayesian.py#L455), ceiling filter [`bayesian.py:458`](flow_controller/domain/bayesian.py#L458).

<!-- code: flow_controller/domain/bayesian.py:449,455,458 -->
```python
tried = np.array([(np.asarray(t["point"]) - lower) / span for t in trials])
...
pool = pool[keep]
...
feasible_mask = config.targets_batch(lower + pool * span, limits=limits or {},
```

The first point of a campaign is the feasible candidate nearest the centre of the box. Every later
initial point is the candidate farthest from its nearest tried point, the maximin rule. Figure 3
shows the picks in order.

```math
\begin{aligned}
u^{\ast} &= \arg\min_{u\in\mathcal F}\left\lVert u-\tfrac12\mathbf 1\right\rVert_2 && (T=\varnothing)
\\ u^{\ast} &= \arg\max_{u\in\mathcal F}\,\min_{v\in T}\lVert u-v\rVert_2 && (T\ne\varnothing)
\end{aligned}
```

Code: centre rule [`bayesian.py:490`](flow_controller/domain/bayesian.py#L490), maximin distances [`bayesian.py:488`](flow_controller/domain/bayesian.py#L488), largest distance [`bayesian.py:488`](flow_controller/domain/bayesian.py#L488).

<!-- code: flow_controller/domain/bayesian.py:487-490 -->
```python
if len(tried):
    index = int(np.argmax(pool_distance))
else:
    index = int(np.argmin(np.linalg.norm(pool - .5, axis=1)))
```

![Figure 3. Sobol candidate pool and the first six initial tests.](docs/figures/initial-design.svg)

*Figure 3. The initial design in two variables. The first test is the candidate nearest the centre. Each later test is the candidate farthest from every test so far.*

| Name in code | Value ($d$ searched variables) | Meaning |
| --- | --- | --- |
| `initial_points` | default $2d$, allowed $d+1$ to 100 | $n_{init}$ ([`bayesian.py:109`](flow_controller/domain/bayesian.py#L109)) |
| `candidate_pool_size` | default $\max(1024,256d)$, allowed 64 to 65 536 | $n_{pool}$ ([`bayesian.py:118`](flow_controller/domain/bayesian.py#L118)) |

### 4.9 Gaussian-process model

The Gaussian-process (GP) model predicts corrected NO at untested conditions, together with the
uncertainty of that prediction. The search and the maps both build it in
[`bayesian.py:351`](flow_controller/domain/bayesian.py#L351). The conditioning equations are those
of Williams and Rasmussen [[R10](#ref-r10)].

The inputs are the measured operating points of the completed tests
([Section 4.4](#44-measured-operating-point)), normalised by the bounds. The response is corrected NO
([Section 4.5](#45-corrected-no)), centred on its mean and divided by its spread.

<table>
<tr>
<td>

```math
\begin{aligned}
u_{ij} &= \frac{x_{ij}-l_j}{h_j-l_j}
\\ \tilde y_i &= \frac{y_i-\bar y}{s_y}
\\ s_y &= \max\big(\mathrm{std}(y),\,1\ \mathrm{ppm}\big)
\end{aligned}
```

</td>
<td>

Code: inputs [`bayesian.py:494`](flow_controller/domain/bayesian.py#L494), centre [`bayesian.py:362`](flow_controller/domain/bayesian.py#L362), scaled response [`bayesian.py:369`](flow_controller/domain/bayesian.py#L369), scale [`bayesian.py:496`](flow_controller/domain/bayesian.py#L496).

<!-- code: flow_controller/domain/bayesian.py:362,369,494,496 -->
```python
centre = float(response.mean())
...
gp.fit(x, (response - centre) / scale)
...
x = (np.array(observed) - lower) / span
...
scale = max(float(y.std()), 1.0)
```

</td>
</tr>
</table>

- $x_{ij}$: measured value of variable $j$ in completed test $i$.
- $y_i$: corrected NO of completed test $i$, in ppm; $\bar y$: its mean.
- $\mathrm{std}$: population standard deviation over the completed tests.

The kernel sets how strongly the model links the NO at two conditions. It is a constant times a
Matérn-5/2 correlation, which falls with scaled distance, plus white noise.

```math
\begin{aligned}
k(u,u') &= C\,m(r)+\sigma_w^2\,\delta_{uu'}
\\ m(r) &= \left(1+\sqrt5\,r+\tfrac53r^2\right)e^{-\sqrt5\,r}
\\ r^2 &= \sum_{j=1}^{d}\frac{(u_j-u'_j)^2}{\ell_j^2}
\end{aligned}
```

- $C$: signal variance.
- $\ell_j$: length scale of variable $j$, one per variable.
- $\sigma_w^2$: white-noise variance; $\delta_{uu'}$: 1 for the same test and 0 otherwise.

Code: kernel [`bayesian.py:363`](flow_controller/domain/bayesian.py#L363) to [`bayesian.py:364`](flow_controller/domain/bayesian.py#L364).

<!-- code: flow_controller/domain/bayesian.py:363-364 -->
```python
kernel = ConstantKernel(1.0, (1e-3, 1e3)) * Matern(
    [.3] * x.shape[1], LENGTH_SCALE_BOUNDS, nu=2.5) + WhiteKernel(.01, (1e-6, 1.0))
```

![Figure 4. Matérn-5/2 correlation against distance for three length scales.](docs/figures/matern-length-scale.svg)

*Figure 4. A short length scale means NO at nearby points is only weakly related, so the model's uncertainty grows quickly away from a test.*

This is the Matérn family [[R11](#ref-r11)] at smoothness 5/2, in the per-variable form that Snoek
et al. use for Bayesian optimisation [[R8](#ref-r8)]. Figure 4 plots $m(r)$. A short $\ell_j$ lets
the response change quickly along variable $j$.

Each test's supplied standard error adds a known noise variance. The white-noise term absorbs the
scatter that these known variances do not explain.

<table>
<tr>
<td>

```math
\alpha_i=\left(\frac{s_i}{s_y}\right)^2+10^{-8}
```

</td>
<td>

Code: standard errors [`bayesian.py:497`](flow_controller/domain/bayesian.py#L497), known variance [`bayesian.py:365`](flow_controller/domain/bayesian.py#L365).

<!-- code: flow_controller/domain/bayesian.py:365-366,497 -->
```python
gp = GaussianProcessRegressor(kernel=kernel, alpha=(sem / scale) ** 2 + 1e-8,
                             n_restarts_optimizer=1, random_state=seed)
...
errors = np.array([t["result"].get("corrected_sem") or 0 for t in completed])
```

</td>
</tr>
</table>

- $s_i$: standard error of $y_i$ in ppm, 0 when absent.

$C$, $\ell_j$ and $\sigma_w^2$ are point estimates that maximise the log marginal likelihood within
their bounds, from the starting values and one random restart
([`bayesian.py:366`](flow_controller/domain/bayesian.py#L366)).

The **latent** posterior describes the noise-free response. The noise terms enter only through
$\Sigma$, the covariance of the noisy data.

```math
\begin{aligned}
\Sigma &= K+\sigma_w^2 I+\mathrm{diag}(\alpha)
\\ \mu(u) &= k(u)^{\mathsf T}\Sigma^{-1}\tilde y
\\ \sigma^2(u) &= \max\left(C-k(u)^{\mathsf T}\Sigma^{-1}k(u),\;0\right)
\end{aligned}
```

- $K$: matrix of $C m(r)$ between each pair of completed tests.
- $k(u)$: vector of $C m(r)$ between $u$ and each completed test.
- $\mu(u)$, $\sigma(u)$: latent mean and SD in standardised units; in ppm, $\bar y+s_y\mu(u)$ and $s_y\sigma(u)$.

Code: signal part [`bayesian.py:327`](flow_controller/domain/bayesian.py#L327), Cholesky solve [`bayesian.py:329`](flow_controller/domain/bayesian.py#L329), mean [`bayesian.py:330`](flow_controller/domain/bayesian.py#L330), variance [`bayesian.py:331`](flow_controller/domain/bayesian.py#L331), wrapper [`bayesian.py:373`](flow_controller/domain/bayesian.py#L373).

<!-- code: flow_controller/domain/bayesian.py:327,329-331 -->
```python
kernel = gp.kernel_.k1
...
v_c = solve_triangular(gp.L_, cross_c.T, lower=True, check_finite=False)
mu_c = cross_c @ gp.alpha_
variance = np.maximum(kernel.diag(candidates) - np.einsum("ij,ij->j", v_c, v_c), 0.0)
```

The prior mean is zero in standardised units, so far from every test $\mu(u)$ returns to $\bar y$.

| Name in code | Value | Meaning |
| --- | --- | --- |
| `ConstantKernel(1.0, (1e-3, 1e3))` | start 1, bounds $10^{-3}$ to $10^{3}$ | signal variance $C$ |
| `Matern([.3] * d, LENGTH_SCALE_BOUNDS, nu=2.5)` | start 0.3, bounds 0.03 to 3.0 | length scales $\ell_j$ ([`bayesian.py:44`](flow_controller/domain/bayesian.py#L44)) |
| `WhiteKernel(.01, (1e-6, 1.0))` | start 0.01, bounds $10^{-6}$ to 1 | white-noise variance $\sigma_w^2$ |
| `alpha` | $+10^{-8}$ | numerical floor on each $\alpha_i$ |
| `max(..., 1.0)` | 1 ppm | floor on $s_y$ |
| `n_restarts_optimizer` | 1 | extra random starts of the hyperparameter fit |

### 4.10 Noisy expected improvement

After the initial design, the next test is the feasible candidate with the largest **noisy expected
improvement** (NEI) of corrected NO. Lower NO is better. The equations are in the standardised units
of [Section 4.9](#49-gaussian-process-model).

*(a) Expected improvement with a known best value.* Suppose the lowest NO so far, $b$, were known
exactly. The expected improvement of a candidate is the average amount by which its NO would fall
below $b$, counting zero when it would not.

```math
\begin{aligned}
\mathrm{EI} &= (b-\mu)\,\Phi(z)+\sigma\,\varphi(z)
\\ z &= \frac{b-\mu}{\sigma}
\end{aligned}
```

- $\mu$, $\sigma$: the model's mean and SD for the candidate's noise-free NO.
- $\Phi$, $\varphi$: standard normal distribution and density functions.

Code: closed form [`bayesian.py:411`](flow_controller/domain/bayesian.py#L411) (evaluated with the values of step (d)).

<!-- code: flow_controller/domain/bayesian.py:411 -->
```python
ei = improvement * ndtr(z) + sigma[None, :] * np.exp(-0.5 * z * z) * inv_sqrt_2pi
```

This is the minimisation form of the expected improvement of Jones et al. [[R7](#ref-r7)]. The first
term rewards a low predicted mean and the second rewards uncertainty. Figure 5 shows the model and
the expected improvement for one variable.

![Figure 5. A one-variable example of the model and the expected-improvement score.](docs/figures/gp-and-ei.svg)

*Figure 5. A one-variable example computed by the application's own functions. The score is high where the mean is low or the uncertainty is wide, and falls to zero at points already tested.*

*(b) The best value is uncertain.* Every measurement contains noise, so the lowest reading may be
low partly by chance. Using it as $b$ would send the search back to a lucky point, so the program
treats the true NO at the tested conditions as uncertain.

```math
f_B\sim\mathcal N\left(\mu_B,\,K_{BB}\right)
```

Code: tested conditions [`bayesian.py:498`](flow_controller/domain/bayesian.py#L498), posterior blocks [`bayesian.py:389`](flow_controller/domain/bayesian.py#L389).

<!-- code: flow_controller/domain/bayesian.py:389,498 -->
```python
mu_b, mu_c, cov_b, cov_bc, var_c = _latent_posterior(
...
tested, unique_idx = np.unique(x, axis=0, return_index=True)
```

- $B$: the distinct tested conditions; $f_B$: the noise-free NO at them.
- $\mu_B$, $K_{BB}$: their latent posterior mean vector and covariance matrix.

*(c) Fantasies.* The program draws $M=128$ plausible sets of true values at the tested conditions,
called **fantasies**. Each fantasy has its own best value.

```math
\begin{aligned}
\epsilon &= \max\left(10^{-10},\;10^{-8}\max_i(K_{BB})_{ii}\right)
\\ LL^{\mathsf T} &= K_{BB}+\epsilon I
\\ f_B^{(m)} &= \mu_B+L\,\xi^{(m)},\qquad \xi^{(m)}\sim\mathcal N(0,I)
\end{aligned}
```

- $L$: Cholesky factor; $\epsilon$: jitter that keeps the factorisation stable.
- $m=1,\ldots,M$ indexes the fantasies.

Code: jitter [`bayesian.py:391`](flow_controller/domain/bayesian.py#L391), Cholesky factor [`bayesian.py:392`](flow_controller/domain/bayesian.py#L392), draws [`bayesian.py:394`](flow_controller/domain/bayesian.py#L394).

<!-- code: flow_controller/domain/bayesian.py:391-392,394 -->
```python
jitter = max(1e-10, float(np.max(np.diag(cov_b))) * 1e-8)
chol = np.linalg.cholesky(cov_b + np.eye(len(baseline)) * jitter)
...
fantasies = mu_b[:, None] + chol @ z_draws
```

*(d) The candidate given a fantasy.* If a fantasy were true, the prediction at each candidate would
shift towards it and become slightly less uncertain. Expected improvement is then computed against
that fantasy's best value.

```math
\begin{aligned}
W &= \left(K_{BB}+\epsilon I\right)^{-1}K_{Bc}
\\ \mu_c^{(m)} &= \mu_c+\left(f_B^{(m)}-\mu_B\right)^{\mathsf T}W
\\ \sigma_c^2 &= \max\left(\sigma^2(c)-K_{cB}W,\;10^{-12}\right)
\\ \Delta^{(m)} &= \min_i f_{B,i}^{(m)}-\mu_c^{(m)}
\\ z^{(m)} &= \Delta^{(m)}/\sigma_c
\\ \mathrm{EI}^{(m)}(c) &= \Delta^{(m)}\,\Phi\big(z^{(m)}\big)+\sigma_c\,\varphi\big(z^{(m)}\big)
\end{aligned}
```

- $c$: a candidate in the feasible pool $\mathcal F$; $\mu_c$, $\sigma^2(c)$: its latent mean and variance.
- $K_{Bc}=K_{cB}^{\mathsf T}$: latent posterior covariance between $B$ and $c$.
- $\min_i f_{B,i}^{(m)}$: the best value $b^{(m)}$ of fantasy $m$.

Code: weights [`bayesian.py:396`](flow_controller/domain/bayesian.py#L396), conditional mean [`bayesian.py:407`](flow_controller/domain/bayesian.py#L407), conditional SD [`bayesian.py:408`](flow_controller/domain/bayesian.py#L408), improvement [`bayesian.py:409`](flow_controller/domain/bayesian.py#L409), standardised gain [`bayesian.py:410`](flow_controller/domain/bayesian.py#L410); $\mathrm{EI}^{(m)}$ is the line given in step (a).

<!-- code: flow_controller/domain/bayesian.py:396,407-410 -->
```python
u = solve_triangular(chol, cov_bc, lower=True, check_finite=False)
...
means = mu_blk[None, :] + z_draws_t @ u_blk
sigma = np.sqrt(np.maximum(var_blk - np.einsum("ij,ij->j", u_blk, u_blk), 1e-12))
improvement = min_fantasy - means
z = improvement / sigma[None, :]
```

*(e) Score and choice.* The score of a candidate is its expected improvement averaged over all
fantasies. The next test is the candidate with the highest score.

<table>
<tr>
<td>

```math
\begin{aligned}
\mathrm{NEI}(c) &= \max\left(\frac1M\sum_{m=1}^{M}\mathrm{EI}^{(m)}(c),\;0\right)
\\ u_{next} &= \arg\max_{c\in\mathcal F}\mathrm{NEI}(c)
\end{aligned}
```

</td>
<td>

Code: average over fantasies [`bayesian.py:412`](flow_controller/domain/bayesian.py#L412), choice [`bayesian.py:503`](flow_controller/domain/bayesian.py#L503).

<!-- code: flow_controller/domain/bayesian.py:412,503 -->
```python
ei_out[start:stop] = np.maximum(ei.mean(axis=0), 0.0)
...
index = int(np.argmax(acquisition))
```

</td>
</tr>
</table>

The suggestion stores three values for the chosen candidate, in ppm:

| Key | Value | Code |
| --- | --- | --- |
| `expected_improvement` | $s_y \mathrm{NEI}(u_{next})$ | [`bayesian.py:529`](flow_controller/domain/bayesian.py#L529) |
| `predicted_no` | $\bar y+s_y\mu_c$ | [`bayesian.py:527`](flow_controller/domain/bayesian.py#L527) |
| `latent_sd` | $s_y\sigma(c)$, the unconditional SD, not $\sigma_c$ | [`bayesian.py:528`](flow_controller/domain/bayesian.py#L528) |

This is the noisy EI of Letham et al. [[R9](#ref-r9)] with ordinary rather than quasi-Monte Carlo
draws, no outcome constraints and a finite candidate pool. There is no exploration parameter.
Exploration still happens because the $\sigma_c\varphi$ term rewards uncertain candidates and the
spread of $b^{(m)}$ credits candidates that could beat an uncertain best value.

| Name in code | Value | Meaning |
| --- | --- | --- |
| `MONTE_CARLO_DRAWS` | 128 | fantasies $M$ ([`bayesian.py:50`](flow_controller/domain/bayesian.py#L50)) |
| `jitter` | $\max(10^{-10},10^{-8}\max_i(K_{BB})_{ii})$ | added to the diagonal of $K_{BB}$ |
| variance floor | $10^{-12}$ | lower limit on $\sigma_c^2$ |

### 4.11 Convergence checks and campaign plan

The convergence readout judges whether more tests are likely to lower corrected NO. It is a
stopping guide and never stops the campaign. The plan sets how many tests the campaign will run.

#### Diagnostics stored with each suggestion

Each model suggestion stores the values below, with NO values in ppm. They are computed after the
NEI scores with no further random draws, so they never change the suggested point. $B$, $\mu$,
$\sigma$ and $\mathcal F$ are as in [Section 4.10](#410-noisy-expected-improvement).

| Key | Equation | Code |
| --- | --- | --- |
| `best_model_point` | $x_b=l+u_b\odot(h-l)$, with $u_b=\arg\min_{u\in B}\mu(u)$ | [`bayesian.py:504`](flow_controller/domain/bayesian.py#L504) |
| `best_model_no` | $\hat y_b=\bar y+s_y \mu(u_b)$ | [`bayesian.py:509`](flow_controller/domain/bayesian.py#L509) |
| `lowest_lcb_elsewhere` | $L=\min\left[\bar y+s_y\big(\mu(u)-\kappa \sigma(u)\big)\right]$ over $u\in\mathcal F$ with $\max_j\lvert u_j-u_{b,j}\rvert>\rho$; null if there is none | [`bayesian.py:506`](flow_controller/domain/bayesian.py#L506), [`bayesian.py:507`](flow_controller/domain/bayesian.py#L507) |
| `noise_sd_ppm` | $\hat\sigma_{fit}=s_y \sigma_w$ | [`bayesian.py:514`](flow_controller/domain/bayesian.py#L514) |
| `matern_length_scales` | $\ell_1,\ldots,\ell_d$ | [`bayesian.py:518`](flow_controller/domain/bayesian.py#L518) |

The best point is always a tested condition. The lower-bound multiplier is $\kappa=2$ and the
exclusion radius is $\rho=0.15$ in normalised units.

Code: multiplier [`bayesian.py:47`](flow_controller/domain/bayesian.py#L47), radius [`bayesian.py:48`](flow_controller/domain/bayesian.py#L48).

#### Noise estimate and threshold

Repeated tests give a direct measure of the noise. Without enough repeats, the model's fitted noise
is used instead. The threshold is the larger of that noise and the smallest improvement that
matters, because a gain smaller than the noise could not be confirmed by another test.

```math
\begin{aligned}
\hat\sigma_{rep} &= \sqrt{\frac{1}{\nu}\sum_r\sum_{i=1}^{n_r}\left(y_{r,i}-\bar y_r\right)^2}
\\ \nu &= \sum_r(n_r-1)
\\ \hat\sigma &= \begin{cases}\hat\sigma_{rep}, & \nu\ge2\\ \hat\sigma_{fit}\ \text{of the latest considered suggestion}, & \text{otherwise}\end{cases}
\\ T &= \max\left(\Delta_{min},\,\hat\sigma\right)
\end{aligned}
```

- $r$: a replicate group, an original completed test with its completed repeats. A repeat of a
  repeat joins the original's group.
- $n_r$, $y_{r,i}$, $\bar y_r$: number of values, corrected NO values and mean of group $r$.
- $\hat\sigma=0$ when neither estimate exists; $\Delta_{min}$ is set in the plan (below).

Code: pooled SD [`convergence.py:123`](flow_controller/domain/convergence.py#L123), replicate rule [`convergence.py:192`](flow_controller/domain/convergence.py#L192), fitted fallback [`convergence.py:195`](flow_controller/domain/convergence.py#L195), threshold [`convergence.py:197`](flow_controller/domain/convergence.py#L197).

<!-- code: flow_controller/domain/convergence.py:118-123,191-197 -->
```python
for values in groups.values():
    if len(values) >= 2:
        mean = sum(values) / len(values)
        squares += sum((value - mean) ** 2 for value in values)
        dof += len(values) - 1
return (math.sqrt(squares / dof) if dof else None), dof
...
noise, dof = replicate_noise(trials)
if noise is not None and dof >= 2:
    source = "replicates"
else:
    noise = _gain(latest["trial"].get("noise_sd_ppm"))
    source = "model fit" if noise is not None else None
threshold = max(min_improvement, noise or 0.0)
```

#### Checks and states

The checks use the **considered suggestions**: trials of any status that carry
`expected_improvement`, `best_model_no`, `best_model_point` and `lowest_lcb_elsewhere`, all finite,
with a non-negative expected improvement and $L$ finite or null
([`convergence.py:168`](flow_controller/domain/convergence.py#L168)).

The last $m$ considered suggestions are indexed $i=1,\ldots,m$, with $i=m$ the latest. Figure 6
shows the checks and states.

```mermaid
flowchart TD
    start["Completed tests"] --> design{"Fewer than the<br/>initial points?"}
    design -- yes --> s1(["Initial design in progress"])
    design -- no --> enough{"Fewer than m model suggestions<br/>with stored diagnostics?"}
    enough -- yes --> s2(["Not yet assessable"])
    enough -- no --> checks{"All four checks pass<br/>over the last m suggestions?"}
    checks -- no --> s3(["Not converged"])
    checks -- yes --> s4(["Converged"])
```

*Figure 6. The four states of the convergence readout. m is the number of consecutive suggestions
set in the plan (default 3).*

| Check | Passes when | Constant | Code |
| --- | --- | --- | --- |
| 1. Small expected improvement | $\mathrm{EI}_i\le T$ for every $i$ | $\Delta_{min}=1$ ppm by default ([`convergence.py:27`](flow_controller/domain/convergence.py#L27)) | [`convergence.py:208`](flow_controller/domain/convergence.py#L208) |
| 2. No better region elsewhere | $L_i\ge\hat y_{b,i}-T$, or $L_i$ null, for every $i$ | $\kappa=2$, $\rho=0.15$ | [`convergence.py:215`](flow_controller/domain/convergence.py#L215) |
| 3. Stable best point | $D=\max_i\max_j\lvert x_{b,i,j}-x_{b,m,j}\rvert/(h_j-l_j)\le0.05$ | 0.05 ([`convergence.py:34`](flow_controller/domain/convergence.py#L34)) | [`convergence.py:230`](flow_controller/domain/convergence.py#L230), [`convergence.py:234`](flow_controller/domain/convergence.py#L234) |
| 4. Enough tests | $n_a\ge n_{min}$ | $n_{min}=\max(5d,n_{init})$ by default ([`convergence.py:32`](flow_controller/domain/convergence.py#L32)) | [`convergence.py:240`](flow_controller/domain/convergence.py#L240) |

- Check 1 uses the stored `expected_improvement`, $\mathrm{EI}_i=s_y \mathrm{NEI}$, of suggestion $i$.
- Check 2 fails when the model allows a region away from its best point to beat the best estimate by more than $T$.
- Check 3 asks that the model's best point has stopped moving, by at most 5 % of any variable's range.
- Check 4 counts all completed tests $n_a$, imported ones included.

A value exactly at its threshold passes. The readout is in one of four states:

| State | When | Code |
| --- | --- | --- |
| `initial_design` | $n_a<n_{init}$ | [`convergence.py:153`](flow_controller/domain/convergence.py#L153) |
| `insufficient` | fewer than $m$ considered suggestions | [`convergence.py:182`](flow_controller/domain/convergence.py#L182) |
| `converged` | all four checks pass | [`convergence.py:243`](flow_controller/domain/convergence.py#L243) |
| `not_converged` | any check fails | same line |

#### Warnings

Warnings come from the latest considered suggestion and never change the state.

| Condition | Constant | Code |
| --- | --- | --- |
| Best point within $0.02(h_j-l_j)$ of a bound of any variable | `BOUND_TOLERANCE = 0.02` | [`convergence.py:256`](flow_controller/domain/convergence.py#L256), [`convergence.py:259`](flow_controller/domain/convergence.py#L259) |
| $\ell_j\ge0.999\times3.0$: variable treated as having almost no effect | upper length-scale bound | [`convergence.py:266`](flow_controller/domain/convergence.py#L266) |
| Noise not taken from replicates ($\nu<2$) | $\nu\ge2$ needed | [`convergence.py:269`](flow_controller/domain/convergence.py#L269) |
| Converged: repeat the best test 2 to 3 times and test away from it | none | [`convergence.py:271`](flow_controller/domain/convergence.py#L271) |

#### Campaign plan

The plan and the readout settings are fixed when the campaign is created and checked by
[`optimisation.py:70`](flow_controller/core/optimisation.py#L70).

| Key | Symbol | Default | Allowed |
| --- | --- | --- | --- |
| `planned_tests` | $N$ | $10d$ in the dialog ([`qt_optimiser.py:585`](flow_controller/ui/qt_optimiser.py#L585)); null (open-ended) in `default_plan` | null, or $n_{init}$ to 500 and at least $n_{min}$ |
| `min_tests` | $n_{min}$ | $\max(5d,n_{init})$ ([`convergence.py:42`](flow_controller/domain/convergence.py#L42)) | $n_{init}$ to 500 |
| `min_improvement_ppm` | $\Delta_{min}$ | 1 ppm | above 0, at most 5000 ppm |
| `consecutive` | $m$ | 3 ([`convergence.py:28`](flow_controller/domain/convergence.py#L28)) | 1 to 20 |

Tests imported from earlier campaigns ([Section 5.7](#57-importing-earlier-tests)) do not count
towards the plan, so $N$ planned tests means $N$ new tests on the rig. When the plan is reached, a
new suggestion is refused until the plan is extended. Repeats and invalidation still work.

```math
\begin{aligned}
\text{plan reached} &\iff N\ne\text{null}\ \text{and}\ n_c\ge N
\\ N' &= \max(N,\,n_c)+k
\\ N' &\le 500
\end{aligned}
```

- $n_c$: completed tests run by this campaign, imported tests excluded.
- $k\ge1$: tests added by **Extend plan**; $N=0$ for an open-ended plan.

Code: own completed tests [`optimisation.py:283`](flow_controller/core/optimisation.py#L283), plan reached [`optimisation.py:293`](flow_controller/core/optimisation.py#L293), refusal [`optimiser_controller.py:402`](flow_controller/core/optimiser_controller.py#L402), extension base [`optimisation.py:307`](flow_controller/core/optimisation.py#L307), new total [`optimisation.py:308`](flow_controller/core/optimisation.py#L308), limit [`optimisation.py:309`](flow_controller/core/optimisation.py#L309).

<!-- code: flow_controller/core/optimisation.py:283-284,293,307-311; flow_controller/core/optimiser_controller.py:403-406 -->
```python
# optimisation.py
return sum(trial["status"] == "completed" and not trial.get("imported_from")
           for trial in self.trials)
...
return planned is not None and self.completed_count >= planned
...
base = max(plan["planned_tests"] or 0, completed)
new = base + additional
if new > MAX_TRIALS:
    raise ValueError(f"The plan cannot exceed the {MAX_TRIALS}-test limit of one campaign "
                     f"({completed} tests completed). Start a new campaign.")

# optimiser_controller.py
    headline = experiment.convergence()["headline"]
    raise ValueError(f"The planned {experiment.planned_tests} tests are complete "
                     f"({headline.lower()}). Extend the plan to continue.")
self.worker = SuggestionWorker(experiment.config, experiment.trials, self.limits(), self)
```

$N'$ is then validated like a new plan and stored with the readout state at that moment.

### 4.12 Response maps

The maps are fitted after the fact, for display only. `suggest` never calls them, so no map changes
which test is proposed. Each map is a GP of [Section 4.9](#49-gaussian-process-model), fitted with
seed 0 and drawn from its latent mean and SD.

Code: fit [`response_maps.py:137`](flow_controller/domain/response_maps.py#L137), prediction [`response_maps.py:138`](flow_controller/domain/response_maps.py#L138).

| Map | Tests used | Scale and noise | Code |
| --- | --- | --- | --- |
| NO | every completed test, imported ones included; at least $n_{init}$ needed | $s_y$ and standard errors as in Section 4.9 | [`response_maps.py:96`](flow_controller/domain/response_maps.py#L96), [`response_maps.py:118`](flow_controller/domain/response_maps.py#L118) |
| Pressure | completed tests with a pressure result ([Section 4.6](#46-pressure-responses)); drawn only with at least $n_{init}$ of them | $s_P$ below; no standard error, so all noise is fitted | [`response_maps.py:120`](flow_controller/domain/response_maps.py#L120), [`response_maps.py:130`](flow_controller/domain/response_maps.py#L130) |

```math
s_P=\begin{cases}\mathrm{std}(P), & \mathrm{std}(P)>0
\\ \max\left(\lvert\bar P\rvert,\,1\ \mathrm{Pa}\right), & \mathrm{std}(P)=0\end{cases}
```

Code: pressure scale [`response_maps.py:129`](flow_controller/domain/response_maps.py#L129).

<!-- code: flow_controller/domain/response_maps.py:129 -->
```python
scale = float(column.std()) or max(abs(float(column.mean())), 1.0)
```

- $P$: the chosen pressure response, in Pa, over the tests used; $\bar P$: its mean.

With no floor on a positive spread, rescaling the same pressure data does not change the map. One
transducer gives one pressure model. Two give three: one per transducer and one for the larger
reading at each test.

```math
P_{max,i}=\max\left(P_{1,i},\,P_{2,i}\right)
```

Code: larger of two [`response_maps.py:125`](flow_controller/domain/response_maps.py#L125).

<!-- code: flow_controller/domain/response_maps.py:123-125 -->
```python
columns = ([("pressure", pressure)] if pressure.ndim == 1 else
           [("pressure_1", pressure[:, 0]), ("pressure_2", pressure[:, 1]),
            ("pressure_larger", pressure.max(axis=1))])
```

The larger-of-two map is a fit to $P_{max,i}$, so it need not equal the larger of the two transducer
maps. A campaign that mixes one- and two-transducer summaries is rejected
([`response_maps.py:55`](flow_controller/domain/response_maps.py#L55)).
The tab is described in [Section 5.6](#56-maps-tab).

### 4.13 Limits of the method

- No finite set of tests proves a global minimum. A **Converged** readout says only that the model
  sees no better region.
- The model's uncertainty is only as good as its fitted length scales. A length scale at its upper
  bound of 3.0 makes the model confident along that variable with little evidence.
- A dip narrower than the spacing between tests can be missed. The model cannot resolve what no test
  has touched, whatever its shortest length scale.
- More variables need more tests. The defaults grow with $d$: $2d$ initial points, a pool of
  $\max(1024,256d)$, $n_{min}=\max(5d,n_{init})$ and a dialog plan of $10d$.
- The search picks from a finite pool of $N_S$ Sobol points plus 128 local points. The best
  condition between candidates is approached over successive tests, never proposed exactly.
- Noise is modelled as one white-noise variance $\sigma_w^2$ over the whole space, plus the supplied
  standard errors. Noise that changes across the space, near an instability for example, is not
  represented.
- The corrected-NO standard error excludes O2 uncertainty ([Section 4.5](#45-corrected-no)). The
  model therefore treats corrected NO as more certain than it is.
- The convergence checks use the values stored when each test was suggested. They are not
  recomputed after later data, so they can be out of date.
- Tests cluster where NO is low, so the maps are uncertain away from them. A pressure boundary in a
  sparsely tested region is not established by a map.

## 5. Bayesian optimiser: running a campaign

Open the **Bayesian Optimiser** tab. The program suggests and records. It never
sends a flow command: the operator loads each set of targets into the normal fields and applies
them with the normal controls, so MAX FLOW limits and ramps ([Section 2.3](#23-controls-and-safety))
still apply. Safe end points do not imply a safe transition between them.

### 5.1 Code map

The numerical work is in `flow_controller/domain`, which holds pure functions and no reference to the
rig, so nothing there can send a command. Records and checks are in `flow_controller/core/optimisation.py`.
Orchestration, meaning the worker threads, the live session and the LabVIEW trigger, is in
`flow_controller/core/optimiser_controller.py`. The window is `flow_controller/ui/qt_optimiser.py`.

| Calculation or job | File | Code | Section |
| --- | --- | --- | --- |
| Search configuration and limits | `domain/bayesian.py` | [`bayesian.py:66`](flow_controller/domain/bayesian.py#L66) | [4.2](#42-search-variables-and-limits) |
| Flow targets | `domain/rql.py` | [`rql.py:90`](flow_controller/domain/rql.py#L90) | [3.5](#35-flow-targets) |
| Bulk velocity | `domain/rql.py` | [`rql.py:56`](flow_controller/domain/rql.py#L56) | [4.3](#43-bulk-velocity-as-the-throughput-variable) |
| Measured operating point | `core/optimisation.py` | [`optimisation.py:1320`](flow_controller/core/optimisation.py#L1320) | [4.4](#44-measured-operating-point) |
| Corrected NO | `domain/bayesian.py` | [`bayesian.py:304`](flow_controller/domain/bayesian.py#L304) | [4.5](#45-corrected-no) |
| Initial design and suggestion | `domain/bayesian.py` | [`bayesian.py:422`](flow_controller/domain/bayesian.py#L422) | [4.8](#48-initial-space-filling-design) |
| Model fit | `domain/bayesian.py` | [`bayesian.py:351`](flow_controller/domain/bayesian.py#L351) | [4.9](#49-gaussian-process-model) |
| Noisy expected improvement | `domain/bayesian.py` | [`bayesian.py:416`](flow_controller/domain/bayesian.py#L416) | [4.10](#410-noisy-expected-improvement) |
| Convergence | `domain/convergence.py` | [`convergence.py:130`](flow_controller/domain/convergence.py#L130) | [4.11](#411-convergence-checks-and-campaign-plan) |
| Response maps | `domain/response_maps.py` | [`response_maps.py:79`](flow_controller/domain/response_maps.py#L79) | [4.12](#412-response-maps) |
| Pressure metrics | `domain/pressure.py` | [`pressure.py:401`](flow_controller/domain/pressure.py#L401) | [4.6](#46-pressure-responses) |
| TDMS search and matching | `domain/tdms_capture.py` | [`tdms_capture.py:416`](flow_controller/domain/tdms_capture.py#L416) | [4.7](#47-no-response-time-and-window-timing) |
| Analyser response test | `domain/analyser_response.py` | [`analyser_response.py:173`](flow_controller/domain/analyser_response.py#L173) | [4.7](#47-no-response-time-and-window-timing) |
| Campaign file | `core/optimisation.py` | [`optimisation.py:129`](flow_controller/core/optimisation.py#L129) | none |
| Campaign folder and test folders | `core/campaign_export.py` | [`campaign_export.py:337`](flow_controller/core/campaign_export.py#L337) | [5.8](#58-records-and-csv-export) |
| Controller | `core/optimiser_controller.py` | [`optimiser_controller.py:174`](flow_controller/core/optimiser_controller.py#L174) | none |
| Window (UI) | `ui/qt_optimiser.py` | [`qt_optimiser.py:989`](flow_controller/ui/qt_optimiser.py#L989) | none |

### 5.2 Campaign set-up and the campaign file

**Controller assignments.** The optimiser needs one NH3 line, one H2 line and one air line in
Stage 1, and Stage 2 air. Stage 2 fuel lines are needed when a fixed or proposed fuel split is below
100 %. A pilot controller may stay assigned at zero or be unassigned. Every other assigned gas line
must read zero during a measurement
([`optimiser_controller.py:466`](flow_controller/core/optimiser_controller.py#L466)).

**New experiment** ([`qt_optimiser.py:549`](flow_controller/ui/qt_optimiser.py#L549)) collects the
following. The left column holds the search space and the right column holds everything that stays
fixed. The bound fields start blank.

1. Lower and upper bounds for H2 fraction, Stage 1 phi and overall phi, which are always searched.
   Stage 1 phi must be at least 1 and overall phi below 1, with both fuels present
   ([Section 4.2](#42-search-variables-and-limits)).
2. Thermal input and Stage 1 fuel split. Each has a fixed value in the right column until its
   **Search** button is pressed. The button removes the fixed value and shows a lower and an upper
   bound in the left column. Pressing it again reverses this. For a searched variable the campaign
   file stores the middle of its bounds as the nominal value, which nothing reads.
   **Search inlet bulk velocity** replaces thermal input as a search variable, so it removes both
   the fixed thermal input and its button's bounds. It shows the Stage 1 inlet area, taken from the
   combustion card and then fixed for the campaign
   ([Section 4.3](#43-bulk-velocity-as-the-throughput-variable)).
3. The initial design size and candidate pool size
   ([Section 4.8](#48-initial-space-filling-design)). Their minimum and default are set by
   [`bayesian.py:107`](flow_controller/domain/bayesian.py#L107) and
   [`bayesian.py:118`](flow_controller/domain/bayesian.py#L118).
4. The reporting O2 reference, 15 % by default. The default is not a regulatory claim.
   **Use current O₂** ([`qt_optimiser.py:854`](flow_controller/ui/qt_optimiser.py#L854)) copies one
   fresh, validated, uncorrected dry MEXA reading and needs receiver logging switched on. It does
   not average or follow later readings.
5. The minimum averaging window, 30 s by default and 5 to 3600 s.
6. The plan and convergence settings of
   [Section 4.11](#411-convergence-checks-and-campaign-plan). The planned count can be raised later
   with **Extend plan**.

These settings are fixed once the campaign is saved. A change needs a new file.
[`optimisation.py:140`](flow_controller/core/optimisation.py#L140) validates the plan, writes the
campaign file atomically and refuses an existing file name. The file is `.fcbo.json` and is the
authoritative record. **New experiment** puts it in a folder named after the campaign
([`qt_optimiser.py:2128`](flow_controller/ui/qt_optimiser.py#L2128)), which also holds one folder per
test ([Section 5.8](#58-records-and-csv-export)). Its top-level keys are:

| Key | Meaning |
| --- | --- |
| `schema` | Campaign schema number, 6 for new files. |
| `id`, `created_at` | Campaign UUID and creation time. |
| `config` | The `SearchConfig` as saved: variables, bounds, fixed values, reference O2, window length, pool size. |
| `trials` | One record per test, in order ([Section 5.8](#58-records-and-csv-export)). |
| `analyser_response` | Conditions A and B, retained response runs and the selected run ([Section 5.5](#55-no-response-time-test)). |
| `plan` | Planned tests, minimum tests, improvement threshold, consecutive count and the list of extensions. |
| `tdms_source` | The TDMS folder, channels and calibrations, if set ([Section 5.3](#53-pressure-recording-set-up)). |
| `pressure_signature` | Comparison signature fixed by the first attached pressure result. |
| `objective`, `pilot` | Fixed text stating the NO basis and that the pilot is off during measurement. |

The current schema is [`optimisation.py:32`](flow_controller/core/optimisation.py#L32). The loader
accepts the schemas in [`optimisation.py:33`](flow_controller/core/optimisation.py#L33) and the
next save writes schema 6. Earlier applications cannot read schema 6, so keep a copy before an old
file is saved. Keys left by the removed mapping mode are ignored on load. A file without `plan`
loads as open-ended with the default settings.

Every save goes through [`optimisation.py:112`](flow_controller/core/optimisation.py#L112). The
whole snapshot is written to a temporary file, flushed to disk and swapped in at
[`optimisation.py:123`](flow_controller/core/optimisation.py#L123), so a failure leaves the previous
complete file. A campaign holds at most
[`optimisation.py:39`](flow_controller/core/optimisation.py#L39) tests, and a file larger than
[`optimisation.py:40`](flow_controller/core/optimisation.py#L40) bytes is refused on load.

**Open** resumes a saved campaign, including a pending test, without loading target fields or
applying flows. An unfinished window is not resumed after the application closes, and typed
measurement text is not saved until **Save result**. Fitting uses scikit-learn and SciPy, so run `install.bat` after upgrading an older
installation.

### 5.3 Pressure recording set-up

Pressure is optional for every test. It uses LabVIEW's existing recording control and the `log` and
`stop` datagrams of [Section 2.6](#26-labview-udp-trigger), so the LabVIEW VI needs no change. After
each test the flow app checks that LabVIEW wrote the TDMS file. It reads the files later, on request,
and calculates the responses of [Section 4.6](#46-pressure-responses)
([Section 5.6](#56-maps-tab)). Reading TDMS needs the optional `npTDMS` package
([Section 1.2](#12-manual-installation)).

Click **TDMS source…** in the test in hand once per campaign.
[`tdms_capture.py:46`](flow_controller/domain/tdms_capture.py#L46) checks the profile.

| Field | Rule | Code |
| --- | --- | --- |
| **Recording folder** | An existing absolute folder. Only its own `.tdms` files are searched, not subfolders, and it may hold at most 5,000 of them. | [`tdms_capture.py:57`](flow_controller/domain/tdms_capture.py#L57), [`tdms_capture.py:210`](flow_controller/domain/tdms_capture.py#L210), [`tdms_capture.py:35`](flow_controller/domain/tdms_capture.py#L35) |
| **Pressure transducer 1** and **2**, chosen with **Inspect sample TDMS…** | Two distinct time-domain waveforms. A channel named as an FFT or spectrum is refused. The saved IDs stay `pressure_1` and `pressure_2` whatever the display label. | [`tdms_capture.py:134`](flow_controller/domain/tdms_capture.py#L134), [`tdms_capture.py:174`](flow_controller/domain/tdms_capture.py#L174), [`tdms_capture.py:112`](flow_controller/domain/tdms_capture.py#L112) |
| **Known pressure units** or **Pressure scale (Pa per stored unit)**, and **Pressure offset (Pa)** | The scale $a$ and offset $b$ of [Section 4.6](#46-pressure-responses), per transducer. Pa sets $a=1$ and kPa sets $a=1000$. | [`tdms_capture.py:122`](flow_controller/domain/tdms_capture.py#L122) |
| **Calibration identifier** | Required for each transducer. | [`tdms_capture.py:121`](flow_controller/domain/tdms_capture.py#L121) |
| Clipping limits | An optional pair in stored units. A sample at or beyond a limit rejects the recording. Blank means clipping was not checked. | [`tdms_capture.py:124`](flow_controller/domain/tdms_capture.py#L124), [`tdms_capture.py:375`](flow_controller/domain/tdms_capture.py#L375) |
| **Minimum pressure recording (s)** | Default 1 s, at most 3600 s. It is independent of the NO window. | [`tdms_capture.py:68`](flow_controller/domain/tdms_capture.py#L68) |
| **Spectrum lower** and **upper frequency (Hz)** | Default 0 Hz and Nyquist. | [`tdms_capture.py:71`](flow_controller/domain/tdms_capture.py#L71), [`tdms_capture.py:378`](flow_controller/domain/tdms_capture.py#L378) |
| **Spectral segment** and **overlap (samples)** | Default 4096 and 2048. The overlap must be smaller than the segment, and a segment must fit the record. | [`tdms_capture.py:76`](flow_controller/domain/tdms_capture.py#L76), [`tdms_capture.py:78`](flow_controller/domain/tdms_capture.py#L78) |
| **Fallback sample rate (Hz)** | Used only when the file has no `wf_increment`. When both exist they must agree. | [`tdms_capture.py:242`](flow_controller/domain/tdms_capture.py#L242), [`tdms_capture.py:244`](flow_controller/domain/tdms_capture.py#L244) |
| **If TDMS has no start timestamp, use trigger time** | An explicit fallback for one new file per trigger. The file's duration must match the trigger interval within 2 s. File modification time is never used. | [`tdms_capture.py:253`](flow_controller/domain/tdms_capture.py#L253), [`tdms_capture.py:255`](flow_controller/domain/tdms_capture.py#L255) |

- A new profile records two transducers. A campaign that already holds one-transducer results
  keeps them.
- A group named `converted` does not establish the units. Settle both conversions from the
  acquisition set-up before saving the profile.
- `npTDMS` applies any NI scaling stored in the file. Enter the conversion for the values it
  returns, so the same scaling is not applied twice.
- The two selected slices must have the same rate, start, sample count and timing source
  ([`tdms_capture.py:363`](flow_controller/domain/tdms_capture.py#L363)).
- The first attached pressure result fixes the channels, calibrations, sample rate and analysis
  settings that later results in the campaign must match.
- A recording with no start timestamp can be tied to its test only by the check straight after that
  test, while the file is new. If that check fails, choose the file by hand before saving the result.
- On this rig the expected amplitudes are about 0.2 kPa when stable and 3 to 6 kPa when unstable.
  They are a check after calibration, not calibration factors or classification thresholds.
- The pressure recording can be far shorter than the NO window. A 2 s recording pairs with a 30 s
  NO average ([Section 4.7](#47-no-response-time-and-window-timing)).

The older `flow-pressure-v1` JSON summary and file-ready messages are still accepted for other
integrations ([`optimiser_controller.py:697`](flow_controller/core/optimiser_controller.py#L697)).
`docs/examples` holds sample payloads. The TDMS route needs none of them.

### 5.4 One test, step by step

**The page.** The tab is the record of the campaign
([`qt_optimiser.py:989`](flow_controller/ui/qt_optimiser.py#L989)).

| Part | Contents | Code |
| --- | --- | --- |
| Top row | the campaign file and its fixed settings, with **New experiment**, **Open…** and **Import earlier tests…** | |
| Lane | what the campaign minimises and its plan line, then one entry per test, oldest first. An entry shows the operating point, the target flows, the saved window and the corrected NO. The mark beside it is a tick for a completed test, a filled tick for the lowest NO so far and a dash for an invalid test. | [`qt_optimiser.py:1349`](flow_controller/ui/qt_optimiser.py#L1349) |
| Test in hand | the last entry: the measurement window, the pressure record and the result fields of the pending test. It is absent when no test is pending. | [`qt_optimiser.py:1172`](flow_controller/ui/qt_optimiser.py#L1172) |
| Bar under the lane | the pending test, the ticks of steps 4 and 5, **Extend plan**, **Load target fields**, **Arm LabVIEW** or **Start window**, and **Suggest next test**. The button for the next step is drawn in the accent colour. | [`qt_optimiser.py:1273`](flow_controller/ui/qt_optimiser.py#L1273) |
| Beside the lane | **Model**, **History**, **Maps** and **Response time**. Drag the divider to give them more width. | [`qt_optimiser.py:1506`](flow_controller/ui/qt_optimiser.py#L1506) |

The lane scrolls to a new test when one is suggested. An entry is drawn once and kept until its
test changes ([`qt_optimiser.py:1430`](flow_controller/ui/qt_optimiser.py#L1430)).

**Model.** The tab draws the NO model of [Section 4.9](#49-gaussian-process-model) along one
search variable, chosen beside the chart. The other variables are fixed at the suggested test, or
at the measured point of the lowest test when none is suggested
([`qt_optimiser.py:1621`](flow_controller/ui/qt_optimiser.py#L1621)). The model is fitted again
after every saved result, from the second completed test on, in a background thread and only
while the chart is showing ([`qt_optimiser.py:1652`](flow_controller/ui/qt_optimiser.py#L1652)).
Unlike the maps it does not wait for the initial design
([`response_maps.py:148`](flow_controller/domain/response_maps.py#L148)). Until the initial design
is complete the search is space-filling ([Section 4.8](#48-initial-space-filling-design)) and does
not use this fit.

```math
\begin{aligned}
m(x) &= \bar y+s_y\mu(u)
\\ \mathrm{darker\ band} &= m(x)\pm 2 s_y\sigma(u)
\\ \mathrm{paler\ band} &= m(x)\pm 2 s_y\sqrt{\sigma^2(u)+\sigma_w^2}
\end{aligned}
```

Code: bands [`qt_optimiser.py:1690`](flow_controller/ui/qt_optimiser.py#L1690), fitted noise [`response_maps.py:184`](flow_controller/domain/response_maps.py#L184).

<!-- code: flow_controller/ui/qt_optimiser.py:1690-1694 -->
```python
self._band_low.setData(x, mean - BAND_SIGMAS * sd)
self._band_high.setData(x, mean + BAND_SIGMAS * sd)
spread = BAND_SIGMAS * np.sqrt(sd ** 2 + result["noise_sd"] ** 2)
self._wide_low.setData(x, mean - spread)
self._wide_high.setData(x, mean + spread)
```

- $m(x)$: the line, the model's mean in ppm at the point $x$ on the slice; $u$ is $x$ normalised.
- $s_y\sigma(u)$: latent SD in ppm, how well the mean is known there.
- $s_y\sigma_w$: fitted test-to-test noise in ppm. The paler band is where one more test at $x$ is
  expected to read.

The points are every completed test, the green one the lowest. A test away from the slice need not
lie on the line. The dashed line is the suggested test. **Lowest NO against tests**, below it,
plots each test and the lowest value measured up to it
([`qt_optimiser.py:2530`](flow_controller/ui/qt_optimiser.py#L2530)).

1. **Suggest.** Click **Suggest next test**.
   [`optimiser_controller.py:397`](flow_controller/core/optimiser_controller.py#L397) refuses while a
   test is pending or the plan is reached, then starts a `SuggestionWorker` thread
   ([`optimiser_controller.py:66`](flow_controller/core/optimiser_controller.py#L66)) that calls
   `suggest()`. The window stays responsive and no flow changes.
2. **Save the pending test.** The answer is rechecked against the flow ceilings, then
   [`optimisation.py:436`](flow_controller/core/optimisation.py#L436) saves it with status `pending`,
   a new `capture_id` and an empty window. Only one test can be pending.
3. **Load the targets.** Click **Load target fields**.
   [`optimiser_controller.py:469`](flow_controller/core/optimiser_controller.py#L469) fills the
   target fields, with zero for the pilot and unused lines, and sends nothing. It requires staged
   mode, no running sequence and exactly one controller on every role that is needed or has a
   nonzero target
   ([`optimiser_controller.py:466`](flow_controller/core/optimiser_controller.py#L466)). Each target
   must not exceed its current MAX FLOW
   ([`optimiser_controller.py:456`](flow_controller/core/optimiser_controller.py#L456)). Review every
   field and the transition, apply the flows with the normal controls and let the rig settle.
4. **Prepare the measurement.** Switch the pilot off. Tick **Flows settled**, which states that
   the burner and all flows are settled, with the pilot and every line outside the test at zero,
   and that the analyser is settled or a calibrated delay is available. For live NO
   and O2, connect the bridge on the **NO Analyser** tab with **Save received MEXA logs on this PC** on,
   then tick **Live MEXA capture**. Without live capture, average the analyser's uncorrected dry NO and O2 by hand
   over the window. Tick **Burner photo** to have the camera take one photo as each window starts
   ([Section 2.5](#25-logging-and-graphs)).
5. **Start a window.** **LabVIEW trigger** is ticked to begin with, and the button then reads
   **Arm LabVIEW** ([`qt_optimiser.py:2160`](flow_controller/ui/qt_optimiser.py#L2160)). Check that
   the LabVIEW listener is running ([Section 2.6](#26-labview-udp-trigger)), click **Arm LabVIEW**
   and start the recording in LabVIEW, whose `log` command starts the window
   ([`optimiser_controller.py:614`](flow_controller/core/optimiser_controller.py#L614)). Arming
   snapshots the TDMS folder so a new or changed file can be told apart. Without arming, `log` and
   `stop` keep their ordinary logging meaning. For NO only, untick **LabVIEW trigger**: the button
   then reads **Start window** and starts the window at once
   ([`optimiser_controller.py:985`](flow_controller/core/optimiser_controller.py#L985)). Either way
   [`optimiser_controller.py:485`](flow_controller/core/optimiser_controller.py#L485) first requires
   fresh telemetry, at most
   [`optimiser_controller.py:492`](flow_controller/core/optimiser_controller.py#L492) old, and every
   assigned unit within tolerance of its target. Any line not in the target set must read zero. For
   live capture the response delay is waited out before averaging starts
   ([Section 4.7](#47-no-response-time-and-window-timing)).
6. **Check each sample.** [`optimisation.py:1591`](flow_controller/core/optimisation.py#L1591)
   rejects a polling pass that breaks the flow tolerance of
   [Section 4.4](#44-measured-operating-point). A set point must match its target to the same
   tolerance, or to 1e-6 when the target is zero. A telemetry gap above the freshness limit or a
   window longer than one hour discards the window
   ([`optimiser_controller.py:1049`](flow_controller/core/optimiser_controller.py#L1049)). So does a
   change of rig configuration or run state
   ([`optimiser_controller.py:1159`](flow_controller/core/optimiser_controller.py#L1159)).
7. **Finish the window.** For NO only, click **Finish window** once the minimum duration is covered.
   With pressure, stop the recording in LabVIEW, then hold the same condition while the app
   collects the rest of the NO window. Do not apply the next point at `stop`.
   [`optimiser_controller.py:1061`](flow_controller/core/optimiser_controller.py#L1061) summarises the
   flows (mean, sample SD, minimum, maximum), recomputes the measured operating point and calls
   [`optimisation.py:1369`](flow_controller/core/optimisation.py#L1369). For a LabVIEW window,
   [`optimiser_controller.py:653`](flow_controller/core/optimiser_controller.py#L653) first requires
   `stop`, the NO tail to have elapsed and fresh flow and MEXA coverage of the minimum window. The
   deadline is set at
   [`optimiser_controller.py:642`](flow_controller/core/optimiser_controller.py#L642).
8. **Check the TDMS file.** With a TDMS source,
   [`optimiser_controller.py:824`](flow_controller/core/optimiser_controller.py#L824) starts a worker
   that calls [`tdms_capture.py:416`](flow_controller/domain/tdms_capture.py#L416). It waits for a
   new or changed file to stay unchanged for 2 s and gives up after 60 s. A file whose final
   segment is incomplete is rejected
   ([`tdms_capture.py:180`](flow_controller/domain/tdms_capture.py#L180)). When no file or several
   files match, it reports the problem and never picks the newest. **Choose TDMS file…** then
   retries with a named file under the same checks. The check
   ([`tdms_capture.py:484`](flow_controller/domain/tdms_capture.py#L484)) reads the file's metadata
   only: the channels exist, the sample rate agrees and the waveform covers the `log` to `stop`
   interval for at least the minimum pressure recording. No waveform is read, so clipping and
   non-finite samples are found only when the recording is read
   ([Section 5.6](#56-maps-tab)).
   [`optimisation.py:522`](flow_controller/core/optimisation.py#L522) stores the file's path with
   the pending test.
9. **Save the result.** Live capture fills and locks the NO and O2 means. In manual mode, enter the
    means and an optional NO standard error. Add notes, tick **Uncorrected dry averages from this
    saved window** and click **Save result**. A manual window uses
    [`optimiser_controller.py:1217`](flow_controller/core/optimiser_controller.py#L1217) and a live
    window uses [`optimiser_controller.py:1229`](flow_controller/core/optimiser_controller.py#L1229).
    Both end in [`optimisation.py:607`](flow_controller/core/optimisation.py#L607), which revalidates
    the window, computes corrected NO ([Section 4.5](#45-corrected-no)), writes the condition log
    and saves. Pressure is read afterwards, so a test is saved without it. No flows change.
10. **Or discard the window, or mark the test invalid.** **Discard window** drops the capture and
    leaves the test pending. **Mark test invalid**
    ([`optimiser_controller.py:1248`](flow_controller/core/optimiser_controller.py#L1248)) needs a
    written reason, saves a condition log and excludes the point from the model. Neither stops or
    zeroes the burner.
11. **Continue.** Suggest the next test. The plan line at the top of the lane shows completed tests
    against the planned count, the convergence readout and its notes
    ([Section 4.11](#411-convergence-checks-and-campaign-plan)). When the plan is reached, enter a
    number and click **Extend plan**, or **Set plan** for a campaign without one. The **History**
    tab lists results, repeats a completed point as a separate test and exports CSV.
12. **Read the pressure recordings.** At any time after tests are saved, usually once at the end of
    the campaign, click **Read pressure recordings** on the **Maps** tab
    ([Section 5.6](#56-maps-tab)).

A window is accepted only when all of these hold. They are data-acceptance rules, not safety limits
or proof of a stable flame.

| Rule | Value | Code |
| --- | --- | --- |
| Flow and set point against target, every pass | larger of 0.05 SLPM and 3 % ([Section 4.4](#44-measured-operating-point)) | [`optimisation.py:1597`](flow_controller/core/optimisation.py#L1597) |
| Fresh flow passes in the window | at least 3 | [`optimisation.py:1607`](flow_controller/core/optimisation.py#L1607) |
| Window duration | $W$ to 3600 s | [`optimisation.py:1383`](flow_controller/core/optimisation.py#L1383) |
| New MEXA samples in a live window | at least 3, spanning $W$ | [`records.py:252`](mexa_bridge/records.py#L252) |
| Age of a MEXA reading | at most 5 s | [`records.py:20`](mexa_bridge/records.py#L20) |
| MEXA timestamp ahead of this PC's clock | at most 1 s | [`records.py:193`](mexa_bridge/records.py#L193) |
| Analyser acquisition cycle | at most 3 s | [`records.py:201`](mexa_bridge/records.py#L201) |
| Measured coordinates | inside the campaign bounds | [`optimisation.py:1406`](flow_controller/core/optimisation.py#L1406) |
| Fixed thermal input | within 3 % of its set value | [`optimisation.py:1380`](flow_controller/core/optimisation.py#L1380) |

A disconnect, a source restart, a missing sequence number or an invalid reading discards a live
capture. A simulated source, an unknown reporting basis or an unvalidated serial reader cannot feed
the optimiser ([MEXA setup](docs/MEXA_SETUP.md)). A live result is the arithmetic mean of each
channel over the window, corrected afterwards, and each analyser record counts once whatever the
flow polling rate. The standard deviations, ranges, sequence IDs and audit-log path are saved. The
standard deviation is not turned into a standard error, because successive samples may be
correlated.

### 5.5 NO response-time test

The quantities and acceptance criteria are in [Section 4.7](#47-no-response-time-and-window-timing). The
**Response time** tab is built in [`qt_optimiser.py:2066`](flow_controller/ui/qt_optimiser.py#L2066).
The operator steps are as follows.

1. Settle a live condition and press **Store live as A**
   ([`analyser_response_controller.py:137`](flow_controller/core/analyser_response_controller.py#L137)).
2. Settle a different condition and press **Store live as B**. Storing either condition clears an earlier
   selected run.
3. Return the rig to A and let every flow settle.
4. Press **Start A → B response test** and confirm the displayed transition, including any direct step or
   ramp ([`analyser_response_controller.py:218`](flow_controller/core/analyser_response_controller.py#L218)).
5. Leave the rig alone. The controller records the baseline, commands B, checks the B flows and detects the
   final plateau.

A stored condition holds target and measured flows, controller assignments, capture time and the flow
request. Start is refused unless both conditions use the same assignments, the rig is back at A, flow data
are fresh and the transition is confirmed. B is commanded only after a stable baseline of at least 15 s,
through [`analyser_response_controller.py:243`](flow_controller/core/analyser_response_controller.py#L243) and
`FlowSession.set_role_setpoint`, so the controller assignment, MAX FLOW ceiling, zero lock and configured
ramps all apply. A ramped transition is therefore not an instantaneous step. A cancelled run sends no
return-to-A command and does not zero the rig. The operator remains responsible for the physical state.

Results are stored in `analyser_response` by
[`optimisation.py:368`](flow_controller/core/optimisation.py#L368), with the raw accepted NO
samples, criteria, timings and receiver-log provenance. At most 20 runs are retained. A successful run is
selected for the campaign
([`optimisation.py:412`](flow_controller/core/optimisation.py#L412)). Later live windows wait through
its recommended delay
([`optimisation.py:416`](flow_controller/core/optimisation.py#L416)) before
[`optimiser_controller.py:1015`](flow_controller/core/optimiser_controller.py#L1015) creates the averaging
window. Samples received during the delay stay in the receiver audit logs and are excluded from the mean.
Each live window stores `pre_window_delay_s`, `response_run_id` and `total_observation_s`. Manual windows use
no delay. In an armed LabVIEW window the delay is measured from `log` and is stored under `labview_capture`.

| Rule | Value | Code |
| --- | --- | --- |
| NO range of an accepted sample | 0 to 5000 ppm | [`analyser_response.py:293`](flow_controller/domain/analyser_response.py#L293) |
| Same source ID throughout | non-empty, unchanged | [`analyser_response.py:303`](flow_controller/domain/analyser_response.py#L303) |
| Sequence numbers | advance by exactly 1 | [`analyser_response.py:305`](flow_controller/domain/analyser_response.py#L305) |
| Largest gap between samples | 5 s | [`analyser_response.py:35`](flow_controller/domain/analyser_response.py#L35) |
| Samples per run | 4000 | [`analyser_response.py:37`](flow_controller/domain/analyser_response.py#L37) |
| Minimum stable baseline | 15 s | [`analyser_response.py:20`](flow_controller/domain/analyser_response.py#L20) |
| Baseline search timeout | 120 s | [`analyser_response_controller.py:20`](flow_controller/core/analyser_response_controller.py#L20) |
| B flows held in tolerance before the plateau is accepted | 3 s | [`analyser_response_controller.py:19`](flow_controller/core/analyser_response_controller.py#L19) |
| Response timeout after B is commanded | 900 s | [`analyser_response.py:36`](flow_controller/domain/analyser_response.py#L36) |

The controller also requires every live reading to be valid, not simulated, validated, dry and uncorrected,
from the same receiver log. Loss of MEXA data, flow telemetry or flow tracking, or a change of assignment,
mode, connection, ceiling or ramp policy, discards the run
([`analyser_response_controller.py:404`](flow_controller/core/analyser_response_controller.py#L404)).

### 5.6 Maps tab

**Maps** is available for every campaign. **Refresh maps** is enabled when a campaign is
open, at least `initial_points` tests are completed and no calculation or controller job is running
([`qt_optimiser.py:2021`](flow_controller/ui/qt_optimiser.py#L2021)).

1. Choose the horizontal and vertical variables. Other variables stay at the selected completed test's
   measured value, or at the middle of their bounds.
2. Choose the **Pressure response** (RMS or dominant spectral amplitude, RMS by default).
3. Press **Refresh maps**. [`qt_optimiser.py:1860`](flow_controller/ui/qt_optimiser.py#L1860) starts a
   [`qt_optimiser.py:450`](flow_controller/ui/qt_optimiser.py#L450) thread that calls
   `predict_maps` ([Section 4.12](#412-response-maps)) on a 20 × 20 slice. Infeasible cells are blank.
4. **Show uncertainty (latent SD)** switches between predicted means and latent standard deviations.

The plots are corrected NO in ppm, then pressure in Pa when at least `initial_points` completed tests have a
pressure result. A two-transducer campaign gives one plot per transducer and one for the larger reading. A
bulk-velocity campaign adds a thermal-input plot in kW, calculated at each cell from the flow equations and
not fitted, so it has no uncertainty view. A status line says how many of the completed tests had pressure.
Changing the campaign, slice, flow ceilings or pressure response clears the drawn maps. The maps never affect
which test is suggested and send no flow command.

**Read pressure recordings** reads the TDMS recording of every completed test that has a LabVIEW
interval, a TDMS source and no pressure result yet
([`optimiser_controller.py:874`](flow_controller/core/optimiser_controller.py#L874)). The button shows
how many are waiting. Imported tests are not read here: read them in their own campaign before
importing. The reading runs in the background, one test at a time
([`optimiser_controller.py:128`](flow_controller/core/optimiser_controller.py#L128)), and sends no flow
command.

1. **Find the file.** The file stored by the check after the test is used. If it is no longer there,
   [`tdms_capture.py:596`](flow_controller/domain/tdms_capture.py#L596) searches the campaign's
   current TDMS folder for the one recording whose waveform times cover the `log` to `stop`
   interval. A recording with no start timestamp is never matched this way
   ([`tdms_capture.py:603`](flow_controller/domain/tdms_capture.py#L603)).
2. **Read it.** `process_tdms_capture`
   ([`tdms_capture.py:282`](flow_controller/domain/tdms_capture.py#L282)) crops a continuous
   waveform to the interval, and [`pressure.py:401`](flow_controller/domain/pressure.py#L401)
   computes the responses. The source file is not modified.
3. **Attach the result.** [`optimisation.py:580`](flow_controller/core/optimisation.py#L580) calls
   [`optimisation.py:540`](flow_controller/core/optimisation.py#L540). The pressure IDs must match
   the acquisition, and the recording must lie inside the LabVIEW interval within
   [`optimisation.py:569`](flow_controller/core/optimisation.py#L569), that is 2 s. It must last at
   least the minimum pressure recording and match the campaign's pressure signature. A different
   result for a test that already has one is refused
   ([`optimisation.py:595`](flow_controller/core/optimisation.py#L595)). The result joins the
   test's condition log
   ([`optimisation.py:602`](flow_controller/core/optimisation.py#L602)), and nothing else of a
   completed test changes.

The status line then gives the number of tests read and, for each test not read, the reason. Those
tests stay on the list, so the button can be pressed again once the cause is fixed. For recordings
that were moved, point **TDMS source…** at their new folder first.

### 5.7 Importing earlier tests

**Import earlier tests…** ([`qt_optimiser.py:2143`](flow_controller/ui/qt_optimiser.py#L2143)) calls
[`optimiser_controller.py:338`](flow_controller/core/optimiser_controller.py#L338), which calls
[`optimisation.py:632`](flow_controller/core/optimisation.py#L632) for each chosen `.fcbo.json` file. It
is refused while a test is pending, and a campaign cannot import its own file. No flow command is sent. Only
campaign files and test folders can be imported, because only they tie a saved flow window to its NO, O2 and
pressure.

**Import initial tests** ([`optimiser_controller.py:355`](flow_controller/core/optimiser_controller.py#L355))
does the same from test folders ([Section 5.8](#58-records-and-csv-export)). Copy test folders, or whole
campaign folders, from earlier campaigns into this campaign's `initial tests` folder, then press it.
[`campaign_export.py:266`](flow_controller/core/campaign_export.py#L266) finds every folder holding a
`test.json`, and [`optimisation.py:658`](flow_controller/core/optimisation.py#L658) reads the test and its
campaign's ID and settings from that file, so the source campaign file is not needed. The rules below apply
unchanged. The `imported_from` record names the source file given in `test.json` and the SHA-256 of
`test.json`. A folder that cannot be read is named in the status line, and the others are still imported.
An imported test gets its own folder in this campaign, holding the source's `raw.csv` and `flow_log.csv`
renumbered as this campaign's test.

Each completed test is copied into the open campaign. Four things are copied unchanged, the flow window with
its statistics, the raw NO, O2 and optional NO SEM, the pressure summary when it passes this campaign's
pressure checks (it is dropped otherwise), and the burner-photo record when the test has one. Three things
are recomputed.

- The operating point, from the saved mean flows in this campaign's variables
  ([`optimisation.py:626`](flow_controller/core/optimisation.py#L626)).
- Corrected NO, at this campaign's reference O2
  ([`optimisation.py:717`](flow_controller/core/optimisation.py#L717)).
- The condition log, and the suggestion method, which reads
  [`optimisation.py:54`](flow_controller/core/optimisation.py#L54).

A test is skipped, and counted by reason in the status line, when this campaign could not have recorded it.

| Rule | Tolerance |
| --- | --- |
| Measured coordinate outside this campaign's bounds | bounds, 1e-10 slack |
| Fixed thermal input differs from the measured value | 3 % |
| Fixed stage-1 split differs from the measured value | 3 % ([`optimisation.py:711`](flow_controller/core/optimisation.py#L711)) |
| Saved window shorter than this campaign's minimum | configured window, a check in `validate_window` |
| Same original test already present | by source campaign ID and test ID ([`optimisation.py:705`](flow_controller/core/optimisation.py#L705)) |
| Campaign full | 500 tests |

Pending and invalid source tests are ignored, and a test is never skipped for its pressure. Each imported test
carries an `imported_from` record with the source campaign ID, test ID and number, file name and SHA-256,
import time, and the source test's point, variable names, reference O2 and method. The identity is the
original measurement, so a test imported through a chain still names its first campaign and cannot enter
twice. Repeats imported together stay grouped for the replicate noise estimate. On load,
[`optimisation.py:208`](flow_controller/core/optimisation.py#L208)
and [`optimisation.py:1124`](flow_controller/core/optimisation.py#L1124) reject an edited or
malformed record.

Imported tests count as completed tests for the initial design, the model and the minimum-tests check. They
do not count towards the plan ([`optimisation.py:287`](flow_controller/core/optimisation.py#L287) reports
them separately). If they cover the initial design, the first suggestion comes from the model. The model has
no term for a shift between test days, so only tests from the same rig, calibration and transducer
positions should be imported. Repeat one or two imported conditions early in the new campaign to
check that the rig still reproduces them.

### 5.8 Records and CSV export

A trial record in `trials` has these groups of keys.

| Group | Keys |
| --- | --- |
| Identity | `id`, `number`, `status` (`pending`, `completed` or `invalid`), `method`, `created_at`, `repeat_of`, `capture_id` |
| Suggestion | `point`, and for model suggestions the predicted NO, latent SD, expected improvement, seed, pool counts, flow ceilings, training-data SHA-256 and the fitted kernel, noise and normalisation |
| Window | `window`, holding times, target flows, mean setpoints and flows with per-role statistics, observed point, assignments, rig context at start and end, `mexa` means and statistics, `labview_capture`, pre-window delay |
| Result | `result`, holding raw NO and O2, optional NO SEM, corrected NO, corrected SEM, notes and source (`manual` or `mexa_stream`) |
| Pressure | `pressure`, the validated summary with both channels, calibration, analysis settings, file hash and timing association |
| Pressure recording | `pressure_recording`, present when the check after the test found the file: `path`, `capture_id`, `timing_source`, `start`, `duration_s`, `found_at` ([`optimisation.py:1054`](flow_controller/core/optimisation.py#L1054)) |
| Photo | `photo`, present only when a burner photo was kept: `path`, `capture_id`, `requested_at`, `saved_at` ([`optimisation.py:1038`](flow_controller/core/optimisation.py#L1038)) |
| Provenance | `condition_log` (schema 1, built at completion or invalidation by [`optimisation.py:1073`](flow_controller/core/optimisation.py#L1073)), `imported_from` |

On load, [`optimisation.py:164`](flow_controller/core/optimisation.py#L164) rechecks every trial. It requires
contiguous numbers, unique IDs, at most one pending test, a valid window, a stored corrected NO that matches
the raw readings to 1e-7 ([`optimisation.py:231`](flow_controller/core/optimisation.py#L231)),
a valid pressure summary, well-formed recording and photo records, and a condition log that agrees with the trial
([`optimisation.py:1144`](flow_controller/core/optimisation.py#L1144)). A damaged file is
rejected with a message rather than repaired. The campaign file keeps only the paths, hashes and bounded
summaries of the MEXA, flow and TDMS data. The individual samples of each window are in its test folder,
and TDMS files stay where LabVIEW wrote them.

**Test folders.** Every test with a saved window has a folder in the campaign folder:

```text
burner\
  burner.fcbo.json
  processed.csv             one row per test
  initial tests\            test folders copied from earlier campaigns (Section 5.7)
  burner test 001\
    raw.csv  processed.csv  flow_log.csv  test.json
  burner test 002\
```

| File | Contents | Written |
| --- | --- | --- |
| `raw.csv` | Every analyser record received during the window, with the columns of the MEXA receiver log ([`records.py:25`](mexa_bridge/records.py#L25)). A result typed in by hand adds one `entered average` row with its NO, O2 and SEM. | When the window is saved; the typed row when the result is saved |
| `flow_log.csv` | Every flow-controller pass, with the acquisition-log columns of [Section 2.5](#25-logging-and-graphs) except the `mexa_` block, plus `timestamp_utc` | When the window is saved |
| `processed.csv` | The test's row of the CSV export below. The campaign folder has a `processed.csv` too, with one row per test, for comparing tests. | After every change to a test |
| `test.json` | The test record, with its campaign's ID, file name and settings, for [Section 5.7](#57-importing-earlier-tests) | After every change to the test |

Each row starts with `test`, `trial_id` and `phase`. The phase is `response delay` for samples taken
while the calibrated delay runs ([Section 4.7](#47-no-response-time-and-window-timing)), and `window`
for the samples the window averages. A LabVIEW test runs from the `log` datagram to the end of the NO
tail, and its analyser records before the delayed NO window are `response delay`. The passes are recorded
by the optimiser ([`optimiser_controller.py:1038`](flow_controller/core/optimiser_controller.py#L1038)),
whether or not the acquisition log is on, and both sample files are written just before the window is
saved ([`optimiser_controller.py:1092`](flow_controller/core/optimiser_controller.py#L1092)). A discarded
window writes nothing.

After every save of the campaign file,
[`optimisation.py:334`](flow_controller/core/optimisation.py#L334) calls
[`campaign_export.py:337`](flow_controller/core/campaign_export.py#L337), which rewrites the folders of
tests that changed. Each file is written to a temporary file and swapped in. If the swap fails, usually
because the file is open in Excel, the campaign file is still saved, the status line names the file, and
the next save tries again. A test measured before test folders existed gets a folder with no passes or
analyser records. A campaign file saved outside a folder of its own gets a folder of that name beside it.
**Open folder** opens the campaign folder.

The CSV export ([`optimisation.py:776`](flow_controller/core/optimisation.py#L776)) is an on-demand view
and not the authoritative record. It refuses to overwrite the campaign file. Its column groups are as
follows.

| Group | Contents |
| --- | --- |
| Test | number, status, requested variables, power, split, reference O2, notes |
| Result | raw dry NO and O2, corrected NO and SEM, observed variables |
| Window | start, end, delay, response run, total observation, flow statistics as JSON cells |
| MEXA | source ID, sequence range, sample count, channel SDs, audit-log path, channel statistics as JSON |
| Suggestion and model | method, seed, pool counts, training hash, kernel, length scales, noise, Monte Carlo draws |
| Pressure | capture ID, RMS, dominant amplitude and frequency per transducer, raw file, the recording file found by the check, summary JSON |
| Import | `imported_from_file`, `imported_from_test`, `imported_from_experiment_id`, `imported_from_trial_id` |
| Photo | `photo_file`, `photo_requested_at`, `photo_saved_at` |
| Log | the full compact `condition_log_json` cell |

Text that begins with `=`, `+`, `-` or `@` is prefixed with an apostrophe
([`optimisation.py:945`](flow_controller/core/optimisation.py#L945)) so a spreadsheet does not run it as a formula.

## 6. Files, development and troubleshooting

### 6.1 Configuration and data files

| Data | Default location | Override | Code |
| --- | --- | --- | --- |
| Acquisition logs | `Documents\Flow Controller` | choose a path in the UI | [`session.py:124`](flow_controller/core/session.py#L124) |
| Saved sequences | `Documents\Flow Controller\sequences` | choose a path when saving | [`session.py:119`](flow_controller/core/session.py#L119) |
| Optimiser campaigns | a folder named after the campaign, holding the `.fcbo.json` file and one folder per test | none | [Section 5.8](#58-records-and-csv-export) |
| Full scale, MAX FLOW and ramp settings per unit | `unit_prefs.json` beside the project | `FLOW_CONTROLLER_UNIT_PREFS` | [`unit_prefs.py:34`](flow_controller/core/unit_prefs.py#L34) |
| Combustion inlet and refresh settings | `combustion_prefs.json` beside the project | `FLOW_CONTROLLER_COMBUSTION_PREFS` | [`combustion_prefs.py:31`](flow_controller/core/combustion_prefs.py#L31) |
| UI theme | `ui_theme.json` beside the project | `FLOW_CONTROLLER_UI_CONFIG` | [`qt_config.py:234`](flow_controller/ui/qt_config.py#L234) |

The JSON preference files are optional. A missing or malformed file falls back to safe defaults
and does not stop the application from starting. The interface writes only `mode` to
`ui_theme.json`. Other values in that file are read but have no control in the window.

### 6.2 Project layout

```text
flow_controller/
  domain/          pure assignment, combustion, graphing, RQL, optimiser and safety rules
  infrastructure/  Alicat protocol and the serial worker
  services/        controller discovery
  core/            session, telemetry, logging, ramps, sequences, campaigns and preferences
  ui/              PySide6 interface
  camera_runtime/  bundled USB camera engine, native libraries and licenses
mexa_bridge/        standalone analyser reader, records, transports and relay
scripts/            manual checks and figures, camera runtime build, Windows packaging
third_party/        camera engine provenance, licenses and dependency lock
tests/              hardware-free unit and Qt tests
run.py              source-tree launcher
```

The domain and most core modules import neither serial hardware nor a GUI toolkit, so their
behaviour is testable without a controller. `core.session` is the deliberate Qt-aware boundary. It
receives results from the serial thread and delivers them to the interface through signals. The
optimiser's own files are mapped in [Section 5.1](#51-code-map).

The analyser bridge lives outside `flow_controller/`. The flow app imports its measurement records
and receiver transports, not the bridge window or serial reader, and the relay runs inside the
flow app. Build the standalone bridge ZIP with a new destination name each time, because an
existing ZIP is never replaced:

```powershell
python build_mexa_package.py dist/MEXA-584L-bridge.zip
```

### 6.3 Tests and checks

The suite needs no display and no connected controller:

```powershell
& "$env:USERPROFILE\.flow-controller-v3\venv\Scripts\python.exe" -m pip install pytest
& "$env:USERPROFILE\.flow-controller-v3\venv\Scripts\python.exe" -m pytest tests -q
```

It covers protocol parsing, discovery, assignments, safety selection, ramps, sequences,
preferences, graphing, camera workflows, runtime packaging and Qt behaviour. The calculations of
Sections 3 to 5 are checked by these files:

| Calculation | Test file |
| --- | --- |
| Flow targets and combustion balances | `tests/test_combustion.py`, `tests/test_staged_combustion.py` |
| Search configuration, corrected NO, suggestion, model fit, expected improvement, campaign file, CSV | `tests/test_bayesian.py` |
| Bulk-velocity limits, derived thermal input, suggestion independent of pressure | `tests/test_velocity_mapping.py` |
| Convergence checks, replicate noise, campaign plan and extension | `tests/test_campaign_plan.py` |
| Response maps and pressure values | `tests/test_pressure_mapping.py` |
| Map controls and worker lifetime, TDMS source dialog | `tests/test_qt_pressure_mapping.py` |
| Pressure metrics and summary checks | `tests/test_pressure.py` |
| TDMS timing, file completeness, matching | `tests/test_tdms_capture.py` |
| LabVIEW trigger, delayed collection, pressure attachment, recovery | `tests/test_pressure_integration.py` |
| Analyser response detector | `tests/test_analyser_response.py` |
| Response test controller and tab | `tests/test_qt_analyser_response.py` |
| Condition log and audit records | `tests/test_optimiser_audit_log.py` |
| Importing earlier tests | `tests/test_import_trials.py` |
| Optimiser window and controller | `tests/test_qt_optimiser.py` |
| Fast-path numerical equivalence, CSV detach, ramp wakeup, sequence evaluation | `tests/test_performance_optimisations.py` |

Two scripts keep this manual in step with the code:

| Script | Job |
| --- | --- |
| `scripts/check_manual_links.py` | fails when a code link, a section link, a code box or an equation form no longer holds; `--refresh` rewrites the boxes from their markers after the source moves |
| `scripts/make_manual_figures.py` | redraws Figures 2 to 5 from the application's own model functions |

The tests use synthetic records and hardware-free sessions. They do not replace acceptance on the
rig. Before an experiment, verify scanning, device gas tables, assignments, readback, individual
and batch set points, ramping, logging, reconnecting, the UDP commands, **Zero fuel** and
**Zero all** against the real installation, and check the LabVIEW channels, calibration, clocks
and analyser.

### 6.4 Troubleshooting

| Symptom | Check |
| --- | --- |
| No controllers are found | The selected COM port. One baud rate on every controller and in the application. Unique addresses from `A` to `Z`. The right adapter type (RS-232 or RS-485) and its driver. Cable topology, termination, grounding and power. No other program holding the COM port. |
| Installation fails on a long path | Use `install.bat`, which places the environment under `%USERPROFILE%`. If pip still reports a deeply nested `No such file or directory`, move the project nearer the drive root or enable Windows long paths. |
| The environment was created in an unexpected location | Some Microsoft Store Python installations redirect file writes. Install 64-bit Python from python.org, put `python.exe` on `PATH` and run `install.bat` again. |
| A telemetry field is blank | Alicat firmware varies. The application tries combined telemetry first and falls back to individual register reads. An unsupported field stays blank, and the system log records the detected capability and any communication failure. |
| The window is opaque, not frosted | Untick **Opaque window** in the appearance menu. If it is ticked and greyed out, switch **Transparency effects** on under Windows Settings > Personalisation > Colours. Battery saver switches it off ([Section 2.2](#22-interface)). |
| The frosted window turns a flat colour when another window is in front | Windows 11 draws its acrylic backdrop that way for a window that is not active. It returns when the window is clicked. |
| Set-point fields are off the right edge of the **Operation** tab | The window is too narrow for the sidebar, the controls column and a controller row side by side. Turn on **Controller only view**, drag the sidebar narrower or widen the window. |
| The analyser stream times out | Network status is separate from analyser readiness. Check the listener, firewall and network, not the measurement limits ([MEXA setup](docs/MEXA_SETUP.md)). |

### 6.5 Performance optimisations

The software paths behind live monitoring, plotting, sequence playback, Bayesian inference,
pressure-waveform analysis and DSLR preview are tuned to keep the desktop interface responsive
during long campaigns without changing any hardware safety check, serial settlement delay,
line-buffered logging rule or mathematical result.

| Area | Optimisation | Invariant preserved |
| --- | --- | --- |
| Serial control, ramps and logging | Event-driven wakeups replace 50 ms poll-delay sleeps for zeroing and ramp cancellation; multi-unit zeroing and gas-table discovery share a single serial handle per pass; CSV close detaches the file handle under `_csv_lock` and runs `flush()`/`os.fsync()` off-lock while MEXA snapshot formatting runs outside the lock. | Hardware post-write settlement (`0.05 s`), priority-zero preemption, command ceilings, line-buffered writes (`buffering=1`), per-row `flush()` and `fsync` on close are unchanged. |
| Sequences and live history | `Track.value_at` uses binary search (`bisect_right`), `Track.samples` interpolates in a single $O(S)$ pass and `SequencePlayer` precomputes immutable per-track tables once at replay start; live history windows use `bisect_left` and `itertools.islice`. | Identical setpoint trajectories, opening checks, lag holds and rate limits. |
| Qt interface and live graphs | Live plots convert history deques in C (`np.fromiter`), enable peak-preserving downsampling (`method='peak'`) and `clip_to_view`, and update the shared time axis once; background tabs defer refreshes until shown; live cards, sidebar rows, status tiles and camera property tables skip unchanged text/style updates; `CameraImage` caches scaled pixmaps. | Every reading, alarm, interlock state and unsent-setpoint marker remains visible immediately on the active tab. |
| Bayesian optimiser and response maps | `SearchConfig.targets_batch` evaluates candidate feasibility in vectorised `float64`; nearest-tried distances use `scipy.spatial.cKDTree`; `_latent_posterior` and `_noisy_expected_improvement` reuse symmetric Matérn-5/2 blocks and evaluate candidates with a single triangular solve in bounded chunks; `response_maps` caches fitted GPs (16-entry thread-safe LRU) so slice and axis changes do not refit unchanged models. | Exact `float64` equivalence ($\le 10^{-14}$ relative error), single-threaded BLAS determinism (`threadpool_limits(limits=1)`) and identical RNG streams. |
| Pressure TDMS and campaign persistence | `pressure_metrics` computes calibrated RMS and window SD in bounded blocks (and in-place on owned TDMS buffers) to avoid multi-array 40 MB temporaries; dual-transducer TDMS reads process one channel at a time (halving peak RAM); batch pressure reads index the TDMS folder header once per folder; `Experiment` commits structurally copy only the modified trial and defer CSV folder exports until batch pressure reads finish. | Exact Welch periodic flat-top spectra, clipping/finiteness/SHA-256 verification and atomic save-or-rollback persistence. |
| MEXA link and USB DSLR | Parsed `acquired_epoch()` values and static CSV snapshot fields are cached per sample; `RelayPublisher` replaces its 20 Hz busy-poll with an `asyncio.Event`; `DccEngine` pins managed `.NET System.Byte[]` frames for single-copy transfer, caches `CapabilityEnum` lookups and uses lightweight busy/live-view queries instead of full property snapshots. | Exact acquisition timestamps, freshness enforcement, audit logging and camera keep-awake behaviour. |

## 7. References

A citation identifies the source of a method and does not validate this burner or implementation.

<a id="ref-r1"></a>**R1.** C. E. Baukal and P. B. Eleazer, “Quantifying NOx
for Industrial Combustion Processes,” *Journal of the Air & Waste Management
Association*, 48(1), 52–58, 1998.
[doi:10.1080/10473289.1998.10463664](https://doi.org/10.1080/10473289.1998.10463664).

<a id="ref-r2"></a>**R2.** M. Takriti, P. M. Wynn, D. M. O. Elias, S. E.
Ward, S. Oakley and N. P. McNamara, “Mobile methane measurements: effects of
instrument specifications on data interpretation, reproducibility, and
isotopic precision,” *Atmospheric Environment*, 246, 118067, 2021.
[doi:10.1016/j.atmosenv.2020.118067](https://doi.org/10.1016/j.atmosenv.2020.118067).

<a id="ref-r3"></a>**R3.** A. Horsley, K. Macleod, R. Gupta, N. Goddard and
N. Bell, “Enhanced Photoacoustic Gas Analyser Response Time and Impact on
Accuracy at Fast Ventilation Rates during Multiple Breath Washout,” *PLOS ONE*,
9(6), e98487, 2014.
[doi:10.1371/journal.pone.0098487](https://doi.org/10.1371/journal.pone.0098487).

<a id="ref-r4"></a>**R4.** I. M. Sobol', “On the distribution of points in a
cube and the approximate evaluation of integrals,” *USSR Computational
Mathematics and Mathematical Physics*, 7(4), 86–112, 1967.
[doi:10.1016/0041-5553(67)90144-9](https://doi.org/10.1016/0041-5553(67)90144-9).

<a id="ref-r5"></a>**R5.** A. B. Owen, “Scrambling Sobol' and
Niederreiter–Xing Points,” *Journal of Complexity*, 14(4), 466–489, 1998.
[doi:10.1006/jcom.1998.0487](https://doi.org/10.1006/jcom.1998.0487).

<a id="ref-r7"></a>**R7.** D. R. Jones, M. Schonlau and W. J. Welch,
“Efficient Global Optimization of Expensive Black-Box Functions,” *Journal of
Global Optimization*, 13, 455–492, 1998.
[doi:10.1023/A:1008306431147](https://doi.org/10.1023/A:1008306431147).

<a id="ref-r8"></a>**R8.** J. Snoek, H. Larochelle and R. P. Adams,
“Practical Bayesian Optimization of Machine Learning Algorithms,” *Advances in
Neural Information Processing Systems 25*, 2012.
[Official paper](https://proceedings.neurips.cc/paper/2012/hash/05311655a15b75fab86956663e1819cd-Abstract.html).

<a id="ref-r9"></a>**R9.** B. Letham, B. Karrer, G. Ottoni and E. Bakshy,
“Constrained Bayesian Optimization with Noisy Experiments,” *Bayesian
Analysis*, 14(2), 495–519, 2019.
[doi:10.1214/18-BA1110](https://doi.org/10.1214/18-BA1110).

<a id="ref-r10"></a>**R10.** C. K. I. Williams and C. E. Rasmussen,
“Gaussian Processes for Regression,” *Advances in Neural Information Processing
Systems 8*, 514–520, 1996.
[Official paper](https://proceedings.neurips.cc/paper_files/paper/1995/hash/7cce53cf90577442771720a370c3c723-Abstract.html).

<a id="ref-r11"></a>**R11.** M. S. Handcock and M. L. Stein, “A Bayesian
Analysis of Kriging,” *Technometrics*, 35(4), 403–410, 1993.
[doi:10.1080/00401706.1993.10485354](https://doi.org/10.1080/00401706.1993.10485354).

<a id="ref-r12"></a>**R12.** ISO 8178-1:2020, *Reciprocating internal
combustion engines — Exhaust emission measurement — Part 1: Test-bed
measurement systems of gaseous and particulate emissions*, fourth edition,
2020. [Official standard record](https://www.iso.org/standard/79330.html).
