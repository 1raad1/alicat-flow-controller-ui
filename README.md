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
| [4. Bayesian optimiser: theory](#4-bayesian-optimiser-theory) | the search for low corrected NO: variables, initial design, GP model, noisy EI, convergence, timing, pressure maps |
| [5. Bayesian optimiser: running a campaign](#5-bayesian-optimiser-running-a-campaign) | quick-start checklist, set-up, pressure recording, one test step by step, saved records |
| [6. Files, development and troubleshooting](#6-files-development-and-troubleshooting) | data files, project layout, tests, common faults, performance optimisations |
| [7. References](#7-references) | sources of the methods |

Each quantity the program calculates is given as an equation, followed by a link to the line of
code that evaluates it. Code links have the form `file.py:N` and open that line. The box beside or
below an equation quotes the lines that evaluate it, and a line holding `...` marks code left out
between two quoted pieces. `scripts/check_manual_links.py` checks that every link still points at a
real line and that every box still matches the source.

Tolerances, counts and timeouts are engineering choices of this application unless a citation says
otherwise. Each one is given with its value and the line that sets it.

Four guides stay separate—one interactive browser explainer for the Bayesian optimiser, plus three hardware guides that are used away from this application or ship with the analyser bridge:

| Guide | Covers |
| --- | --- |
| [Interactive Bayesian optimiser guide](docs/bayesian-optimiser-guide.html) | self-contained browser walkthrough with nested explanations, live GP + noisy-EI fantasy sandbox, timing explorer and convergence dashboard |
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

`install.bat` puts the virtual environment in `%USERPROFILE%\.flow-controller-v4\venv`, which
keeps PySide6's deeply nested files out of OneDrive and avoids Windows path-length failures. It
also installs Python.NET, verifies the bundled camera libraries and reports a missing .NET
Framework before it declares the installation complete. The download includes the 64-bit Canon
SDK ([Camera setup](docs/CAMERA.md)).

To run from PowerShell instead (`python -m flow_controller` is equivalent):

```powershell
& "$env:USERPROFILE\.flow-controller-v4\venv\Scripts\python.exe" run.py
```

`uninstall.bat` removes `%USERPROFILE%\.flow-controller-v4`, an older local `.venv` and the
`%USERPROFILE%\.flow-controller-v3` folder that version 3 used. It leaves Python, the source
folder, logs, sequences and preference files in place.

A PC that last ran version 3 has its environment in `.flow-controller-v3`, which version 4 does
not look at: run `install.bat` once to build the new one. An imported Canon SDK has to be
imported again, and `install.bat` offers to.

### 1.2 Manual installation

The pinned `requirements.txt` installs the application with Excel-export support:

```powershell
python -m venv "$env:USERPROFILE\.flow-controller-v4\venv"
& "$env:USERPROFILE\.flow-controller-v4\venv\Scripts\python.exe" -m pip install --upgrade pip
& "$env:USERPROFILE\.flow-controller-v4\venv\Scripts\python.exe" -m pip install -r requirements.txt
```

For development or a minimal install, use the package metadata. Add `.[xlsx]` for Excel export.

```powershell
python -m pip install -e .
```

Reading LabVIEW TDMS pressure files ([Section 5.3](#53-pressure-recording-set-up)) needs the
optional `npTDMS` package. A campaign without pressure does not need it.

```powershell
& "$env:USERPROFILE\.flow-controller-v4\venv\Scripts\python.exe" -m pip install -r requirements-pressure.txt
```

For a package installation, use `python -m pip install -e ".[pressure]"`.

### 1.3 First connection

1. Open **Connection**.
2. Select the COM port and baud rate.
3. Click **Scan A-Z**.
4. Assign a gas and a zone to each controller you intend to use.
5. Select those controllers and click **Connect Selected**. Connecting starts the live readings;
   confirm that they are plausible. It also sets every one of those controllers to zero flow,
   including when you connect again after a **Disconnect**
   ([`session.py:1034`](flow_controller/core/session.py#L1034)). **Disconnect** stops the readings.
6. Open **Operation** to enter set points, start logging or run a saved sequence.

| Rule | Value | Code |
| --- | --- | --- |
| Default baud rate | 57,600 | [`session.py:93`](flow_controller/core/session.py#L93) |
| Addresses probed by a scan | `A` to `Z` | [`session.py:47`](flow_controller/core/session.py#L47) |
| Gas list offered for a controller | the table that device reports | [`discovery.py:123`](flow_controller/services/discovery.py#L123) |

The application does not reconfigure the instruments, so every device on the bus must already use
the selected baud rate. Alicat's common factory default is 19,200. Check the device settings
before treating a failed scan as a wiring fault.

## 2. Operation

### 2.1 Operating modes

The application starts in **Standard** mode on every launch
([`session.py:308`](flow_controller/core/session.py#L308)). Connecting a full RQL assignment does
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
targets and sends nothing ([`session.py:2289`](flow_controller/core/session.py#L2289)). Review them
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
([`qt_main_window.py:448`](flow_controller/ui/qt_main_window.py#L448), [`qt_win_frame.py:427`](flow_controller/ui/qt_win_frame.py#L427)). Off Windows
the system's own title bar is kept ([`qt_win_frame.py:138`](flow_controller/ui/qt_win_frame.py#L138)).

| In the first row | Shows | Click to | Code |
| --- | --- | --- | --- |
| Logging state | **Not logging**, in amber while monitoring runs with no log open. **REC** and the file name while a log is being written. | start or stop the log | [`qt_main_window.py:1036`](flow_controller/ui/qt_main_window.py#L1036) |
| Gear | | open the appearance menu: **Dark**, **Light**, **Transparent tint** and **Tint** | [`qt_main_window.py:1203`](flow_controller/ui/qt_main_window.py#L1203) |

**Sidebar.** Drag its right edge to set its width, from 216 to 460 pixels at the default scale
([`qt_sidebar.py:40`](flow_controller/ui/qt_sidebar.py#L40)).

| Section | Contents | Code |
| --- | --- | --- |
| **Controllers** | shown while the controllers are connected: one row per assigned controller, with its unit, gas, flow in SLPM and set-point field. Rows are under a heading per burner stage in staged mode and in one list otherwise, as on the **Operation** tab. | [`qt_sidebar.py:497`](flow_controller/ui/qt_sidebar.py#L497) |
| **Camera** | **Open** shows a small camera view with a **Live view** button. **Camera tab** opens the full controls. | [`qt_sidebar.py:646`](flow_controller/ui/qt_sidebar.py#L646) |
| **Sequences** | every saved sequence, newest first, with its duration and keyframe count. Point at a row for its rename and delete buttons, or right-click it ([Section 2.4](#24-sequences)). | [`qt_sidebar.py:102`](flow_controller/ui/qt_sidebar.py#L102) |
| **Links** | state of the Alicat bus, the MEXA analyser, the LabVIEW UDP listener and the camera. Click a row to open the tab that manages it. | [`qt_sidebar.py:730`](flow_controller/ui/qt_sidebar.py#L730) |
| **Send and stop** | **Set all flows**, with the number of set-point fields not yet sent, above **Zero fuel** and **Zero all**. Each has its function key at its right-hand edge, and **Set all flows** has **Ramp off** or **Ramp on** before its key ([Section 2.3](#23-controls-and-safety)). | [`qt_main_window.py:549`](flow_controller/ui/qt_main_window.py#L549), [`qt_main_window.py:1069`](flow_controller/ui/qt_main_window.py#L1069) |

**Controller rows.** A row is shaded from its left edge by the flow as a share of the span of the
bar on the controller's card, with a mark on the lower edge at the set point the controller reports
([`qt_sidebar.py:352`](flow_controller/ui/qt_sidebar.py#L352)). The span is kept up to date while
the **Operation** tab is not showing
([`qt_operation_tab.py:2146`](flow_controller/ui/qt_operation_tab.py#L2146)). The field is the
card's own field: a number typed in either appears in both. Enter sends it by the card's route, so
MAX FLOW and the ramp apply ([Section 2.3](#23-controls-and-safety)). An amber edge means the number
has not been sent, and **Set all flows** counts it. A red edge means it is not a number
([`qt_sidebar.py:248`](flow_controller/ui/qt_sidebar.py#L248)).

**Look.** The window is opaque, in dark or light mode. The gear button in the first row
opens the settings menu. **Dark** and **Light** choose the mode. **Transparent tint** turns the
window into frosted glass, with a tinted blur of what is behind it showing through. **Tint** is a
slider, shown while **Transparent tint** is ticked, for how much the frosted window hides of what
is behind it. The choices are kept in `ui_theme.json`
([`qt_config.py:314`](flow_controller/ui/qt_config.py#L314)). There are no other appearance
settings. A mode, or **Transparent tint**, chosen while controllers are connected, or while
monitoring, logging or a sequence is running, is saved at once and applied when that stops
([`qt_main_window.py:1312`](flow_controller/ui/qt_main_window.py#L1312)). **Tint** is
applied as the slider is dragged, at any time
([`qt_main_window.py:1285`](flow_controller/ui/qt_main_window.py#L1285)). The last entry,
**Keyboard shortcuts…**, changes the keys of the three batch commands
([Section 2.3](#23-controls-and-safety)).

With **Transparent tint** on, Windows blurs what is behind the window, by one of two methods
([`qt_win_frame.py:207`](flow_controller/ui/qt_win_frame.py#L207)). Windows fixes the width of
each blur. The application asks for the widest one the build has.

| Windows | Method | Code |
| --- | --- | --- |
| 11, build 22621 or later | the acrylic system backdrop. Windows draws it as a flat colour while another window is in front. | [`qt_win_frame.py:260`](flow_controller/ui/qt_win_frame.py#L260) |
| 10 from build 17134, and 11 before build 22621 | the acrylic composition blur, with the window laying its own tint over it. On Windows 10 the plain composition blur replaces it while the window is dragged or resized, because a window with the acrylic blur trails behind the mouse there. | [`qt_win_frame.py:231`](flow_controller/ui/qt_win_frame.py#L231) |
| 10 before build 17134 | the plain composition blur, which is narrower | |

Both need **Transparency effects** switched on in Windows. Without it the window stays
opaque, **Transparent tint** cannot be ticked, and there is no slider.

Because the width of the blur is fixed, there is no setting for it. **Tint** $s$, from 0 to 100,
sets the tint the window lays over the blur: dark in dark mode, pale in light mode, with alpha $a$
on a scale of 0 to 255 ([`qt_theme.py:148`](flow_controller/ui/qt_theme.py#L148)).

```math
a=a_0+(a_{100}-a_0)\frac{s}{100}
```

| Method | $a_0$ | $a_{100}$ | Before the slider is first moved |
| --- | --- | --- | --- |
| Acrylic system backdrop | 0 | 235 | $a=60$ in dark mode ($s=26$) and $a=0$ in light mode ($s=0$). Windows tints this backdrop itself, so the window adds only a little. |
| Composition blur | 128 | 250 | $a=220$ in dark mode ($s=75$) and $a=200$ in light mode ($s=59$) |

The accent is one blue, `#bbd5da`, in both modes. It fills the button for the next step, such as
**Start Monitoring** and **Start Logging**, and marks a ticked box and a selected row. The fill is
pale, so the text on it is dark in both modes. Green marks a completed test and a controller that
is tracking its set point, in both modes.

| Mode | Accent fill | Selected row | Lines and ticked boxes | Code |
| --- | --- | --- | --- | --- |
| Dark | `#bbd5da` | `#27434a` | `#bbd5da` | [`qt_config.py:103`](flow_controller/ui/qt_config.py#L103) |
| Light | `#bbd5da` | `#dff1f1` | `#4f8591` | [`qt_config.py:192`](flow_controller/ui/qt_config.py#L192) |

The selected row in dark mode and the line tone in light mode are deeper shades of the same hue: a
row has bright text on it in dark mode, and the pale fill does not show as a one-pixel line on a
light background.

The three batch buttons at the foot of the sidebar each have a colour of their own.

| Button | Colour | Drawn as | Code |
| --- | --- | --- | --- |
| **Set all flows** | the accent blue | an outline while no field is waiting, the filled accent button once one is | [`qt_theme.py:482`](flow_controller/ui/qt_theme.py#L482) |
| **Zero fuel** | orange, `#ff8a1f` in dark mode and `#c2570c` in light mode | an outline | [`qt_theme.py:524`](flow_controller/ui/qt_theme.py#L524) |
| **Zero all** | pure red, `#ff0000`, used for nothing else | a filled block | [`qt_config.py:112`](flow_controller/ui/qt_config.py#L112) |

Each gas has one colour, used for its name, the bar on its card, the shading of its sidebar row
and its traces in the sequence editor.

| Gas | Dark | Light | Code |
| --- | --- | --- | --- |
| NH3 | `#c8553d` | `#c8553d` | [`qt_config.py:134`](flow_controller/ui/qt_config.py#L134), [`qt_config.py:221`](flow_controller/ui/qt_config.py#L221) |
| H2 | `#ffd5c2` | `#bd7f63` | |
| Air | `#588b8b` | `#447575` | |
| CH4 | `#f28f3b` | `#c9670f` | |

The light colours of H2, Air and CH4 are deeper shades of the dark ones, because a gas name is text
and the paler tones do not read on a light window.

**Motion.** Eight things are animated. Each moves or fades one small part of the window, so a
frame never has a whole page to repaint. The action itself always happens at once: the tab changes,
the set point is sent and the button takes its new state before anything has finished moving.
**Zero fuel** and **Zero all** are not animated.

| What | Motion | Time | Code |
| --- | --- | --- | --- |
| Tab highlight in the first row | slides to the tab just chosen. Its front edge travels ahead of its back edge, so it stretches on the way and closes up as it lands. | 200 ms | [`qt_motion.py:189`](flow_controller/ui/qt_motion.py#L189) |
| Menus, and the dialogs and message boxes the application builds itself | fade in | 150 ms | [`qt_motion.py:170`](flow_controller/ui/qt_motion.py#L170) |
| **Set all flows** | cross-fades between its outline and its filled look | 150 ms | [`qt_motion.py:277`](flow_controller/ui/qt_motion.py#L277), [`qt_main_window.py:1091`](flow_controller/ui/qt_main_window.py#L1091) |
| Set-point field just sent, on its card and in the sidebar | an accent edge, held for 250 ms and then faded out over 650 ms | 900 ms | [`qt_motion.py:401`](flow_controller/ui/qt_motion.py#L401), [`qt_widgets.py:940`](flow_controller/ui/qt_widgets.py#L940) |
| Mark beside **Scan A-Z** and beside the connection state | a ring turns while the scan or the connection is under way, its arc growing and shrinking, then a tick is drawn and lands a little past its size before settling. The scan's tick stays until the next scan; the connection's is shown for 1.6 s. A scan or connection that fails ends with no tick. | 900 ms a turn, 200 ms for the tick | [`qt_motion.py:421`](flow_controller/ui/qt_motion.py#L421), [`qt_connection_tab.py:755`](flow_controller/ui/qt_connection_tab.py#L755) |
| Toast arriving or leaving | fades in while rising 6 px into its place; fades out, sinking, in less time than it came | 150 ms in, 110 ms out | [`qt_toast.py:199`](flow_controller/ui/qt_toast.py#L199) |
| Card opening or closing | height, fast at first and then settling | 160 ms | [`qt_widgets.py:393`](flow_controller/ui/qt_widgets.py#L393) |
| Panels folding for **Controller only view**, **Sequence** and **Plot controls** | width or height, fast at first and then settling | 220 ms | [`qt_motion_panels.py:124`](flow_controller/ui/qt_motion_panels.py#L124) |

The standard question and error boxes (for example "Connection failed") and the file choosers are
drawn by Qt and Windows and open without a fade.

All eight follow the Windows setting **Animation effects** under Settings > Accessibility > Visual
effects, which is read each time something is about to move
([`qt_motion.py:49`](flow_controller/ui/qt_motion.py#L49)). With it off nothing moves: the highlight
jumps, windows open whole, the ring stands still and the tick is drawn complete.

**Layout.** Layout controls for the active tab are in the row under the first. Run status is along
the bottom, with the optimiser's progress while a test is running
([`qt_main_window.py:1093`](flow_controller/ui/qt_main_window.py#L1093)). **Controller only view** folds the
**Operation** tab's setup controls so only the controllers show, and **Sequence** and **Plot controls**
fold or reopen their panels. None of them stops acquisition or a running sequence. Drag a divider to resize, or double-click it to reset the split.
With a divider focused, the arrow keys resize by 10 pixels, or 50 with Shift
([`qt_motion_panels.py:401`](flow_controller/ui/qt_motion_panels.py#L401)), and Enter folds or
reopens the panel. **Reset layout** restores the default columns.

On the **Operation** tab, a cards column too narrow for a full controller row shows each
temperature under its pressure ([`qt_operation_tab.py:2121`](flow_controller/ui/qt_operation_tab.py#L2121)). A column
narrower than that scrolls sideways. **Controller only view** gives the cards the full width.

**Start and stop buttons.** Logging, camera live view, video, bulb exposures and the temporary MEXA
relay each use one button that shows the action available next. The video button tracks commands
sent from this application, not recording started on the camera body.

**Graphs.** History accumulates from the moment monitoring starts, whether or not a series is
plotted, up to 3,600 samples
([`graph_history.py:96`](flow_controller/core/graph_history.py#L96)). Leaving the tab stops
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
([`combustion_prefs.py:101`](flow_controller/core/combustion_prefs.py#L101)). Pausing the card
affects the display only. The log keeps its equivalence-ratio columns.

### 2.3 Controls and safety

These controls are available from every tab, at the foot of the sidebar: **Set all flows**, then
the two stops under it. The stops act at once, with no confirmation.

| Control | Default key | Action | Code |
| --- | --- | --- | --- |
| **Set all flows** | F5 | held for 1 s, queue every set-point field together, ramped together when **Ramp on** | [`qt_operation_tab.py:128`](flow_controller/ui/qt_operation_tab.py#L128) |
| **Zero fuel** | F9 | zero every assigned controller whose gas name, trimmed and ignoring case, is not `Air` | [`safety.py:30`](flow_controller/domain/safety.py#L30) |
| **Zero all** | F12 | zero every assigned controller | |

**Set all flows is held, not clicked.** Press the button and keep it down. A bar crosses it from
the left in 1 s, and the fields are sent when the bar reaches the other side. Letting go, or
sliding off the button, before then sends nothing. A list above the button shows each flow that
would change, under the zone it is in: the set point its controller reports, the set point its
field would give it, and the difference in SLPM
([`qt_operation_tab.py:1182`](flow_controller/ui/qt_operation_tab.py#L1182)). A flow that would
not change is not listed. The list also shows while the pointer rests on the button. Fields that
are not numbers are counted in one line under the heading, and are not sent. If a field changes during the hold, nothing is sent and the list shows the fields as
they now are ([`qt_main_window.py:784`](flow_controller/ui/qt_main_window.py#L784)).

**Ramp off / Ramp on.** These words stand on the button, before its key, and are clicked to
change. A click on them does not start the hold. With **Ramp off**, each line is sent as its own
card would send it: at the controller's own ramp rate, or straight out. With **Ramp on**, the
button gives up the right of its row to a figure and its unit, and **Set all flows** moves every
line by that figure instead
([`qt_main_window.py:598`](flow_controller/ui/qt_main_window.py#L598)).

| Unit | Every line | So |
| --- | --- | --- |
| `s` | takes this long to reach its new set point | all lines arrive together |
| `SLPM/s` | moves at this pace | a line with further to go arrives later |

Type over the figure to change it, and click the unit to change between the two. Each unit keeps
its own figure: 0.5 to 3600 s, or 0.001 to 100 SLPM/s. A line starts from the flow it reads now.

**Ramp on replaces each controller's own ramp setting for that send**: its ramp rate, its
ramping being **OFF**, and the 10 s minimum that a pilot or air line otherwise takes
([`session.py:1611`](flow_controller/core/session.py#L1611)). The list above the button says how
the lines would be ramped, and names any pilot or air line that would move in less than 10 s. A
set point sent from one card still uses that controller's own setting. **Zero fuel** and **Zero
all** are not ramped: they act at once, and stop a ramp that is under way. The choice and both
figures are kept under `batch_ramp` in `ui_theme.json`
([`qt_config.py:368`](flow_controller/ui/qt_config.py#L368)).

**Keys.** A stop's key is a click on its button. The key of **Set all flows** is a hold of its
button: keep the key down for the full second. One tap shows the list for 2.5 s and sends nothing
([`qt_main_window.py:851`](flow_controller/ui/qt_main_window.py#L851)). The keys work on every
tab. They do nothing while the buttons are greyed out, and nothing while a dialog is open: close
the dialog first.

To change a key, open the gear button in the first row and choose **Keyboard shortcuts…**. Click
a field and press the new key. A key must be a function key or a combination with Ctrl or Alt,
and no two commands may share one ([`qt_shortcuts.py:63`](flow_controller/ui/qt_shortcuts.py#L63)).
A cleared field leaves that command with no key. The change applies at once, during a run as
well, and is kept under `keys` in `ui_theme.json`
([`qt_main_window.py:907`](flow_controller/ui/qt_main_window.py#L907)).

**Unsent set points.** A field is marked **NOT SENT** on its card, and counted on **Set all
flows**, when it has changed since it was last sent and its number $x$ differs from the set point
$s$ the controller reports. Targets the calculator writes into the fields count as changed. A
field that is not a number is marked too, and is left out of the send. With every field already
matching, **Set all flows** does not start its bar and the list says there is nothing to send.

```math
|x-s| > 0.0005\ \mathrm{SLPM}
```

Code: [`qt_widgets.py:1019`](flow_controller/ui/qt_widgets.py#L1019).

<!-- code: flow_controller/ui/qt_widgets.py:1014-1019 -->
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
| Queued set points for the zeroed units are discarded | [`session.py:2129`](flow_controller/core/session.py#L2129) |
| The units are locked while the zero is in progress | [`session.py:2041`](flow_controller/core/session.py#L2041) |
| A nonzero set point for a locked unit is refused when queued | [`session.py:1575`](flow_controller/core/session.py#L1575) |
| It is refused again immediately before the hardware write | [`session.py:1467`](flow_controller/core/session.py#L1467) |

A zero also cancels active ramps and sequence replay. It keeps the serial connection and monitoring
running so the result can be verified. Stopping monitoring or closing the application is not a
substitute for zeroing the rig.

**Serial worker.** One worker owns all hardware I/O. Typed set points, batch sends, ramps and
sequence replay pass through the same queue and interlocks. Zeroing with monitoring stopped uses
temporary connections on that worker. After 10 consecutive read timeouts from one unit, the
application treats the port as unresponsive and restarts monitoring
([`session.py:55`](flow_controller/core/session.py#L55),
[`session.py:1363`](flow_controller/core/session.py#L1363)). **Reconnect** closes and reopens the
connections, keeps assignments and history, and writes each controller's last set point back to
it. So do the automatic restart and **Start Monitoring**. The last set point includes one that was
sent but whose reply timed out, so a lost reply does not undo a zero
([`session.py:1436`](flow_controller/core/session.py#L1436)). Disconnecting and connecting again does not
write old set points back. It starts from zero.

**Readings that stop.** When a controller misses two passes in a row, its flow changes to `--` on
the **Operation** cards, in the sidebar and on the **Connection** page
([`session.py:59`](flow_controller/core/session.py#L59)). The combustion estimate and the stage total that count
that line also show `--`. When monitoring stops, every reading does the same. The gas may still be
flowing.

**Controller settings.** The menu on a live controller card holds four settings.

| Setting | Effect | Code |
| --- | --- | --- |
| **FULL SCALE** | SLPM span of the card's bar. A display setting, not a hardware limit. `auto` or `0` gives an automatic span. | |
| **MAX FLOW** | Largest set point this application may command. Checked when a set point is queued and again before every hardware write. Lowering it below the last commanded value zeroes that controller. `none` removes it. | [`session.py:592`](flow_controller/core/session.py#L592), [`session.py:1565`](flow_controller/core/session.py#L1565), [`session.py:1461`](flow_controller/core/session.py#L1461), [`session.py:570`](flow_controller/core/session.py#L570) |
| **RAMP** | Rate limit $r$ in SLPM s<sup>−1</sup> for typed, batch, calculated and replayed set points. | [`session.py:674`](flow_controller/core/session.py#L674) |
| **OFF** | Disables ramping for that controller, including the 10 s minimum below. Every controller starts in this state. | [`session.py:620`](flow_controller/core/session.py#L620), [`session.py:669`](flow_controller/core/session.py#L669) |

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

Code: duration [`session.py:674`](flow_controller/core/session.py#L674), minimum [`session.py:676`](flow_controller/core/session.py#L676), steps [`session.py:2269`](flow_controller/core/session.py#L2269), value at each step [`ramps.py:33`](flow_controller/core/ramps.py#L33).

<!-- code: flow_controller/core/session.py:671-677,2268-2271; flow_controller/core/ramps.py:33 -->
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
| `MANUAL_RAMP_S` | 10 s | shortest move on a pilot or air line with ramping on ([`session.py:100`](flow_controller/core/session.py#L100)) |
| `RAMP_STEP_S` | 0.5 s | nominal time between steps ([`session.py:105`](flow_controller/core/session.py#L105)) |
| `MAX_RAMP_STEPS` | 600 | most steps in one move ([`session.py:109`](flow_controller/core/session.py#L109)) |

With $T=0$ the set point is written as one step. To use a ramp, enter a rate and clear the red
**OFF** latch. The rate stays editable while OFF and takes effect once the latch is cleared.

The newest command decides a line's flow. A set point sent to a line that is still ramping, or a
sequence that starts on it, stops the ramp on that line
([`session.py:2242`](flow_controller/core/session.py#L2242)). Other lines keep ramping.

### 2.4 Sequences

A sequence stores what the application was asked to do, as keyframes on one track per role. It
does not store the measured response of the rig.

**Record.**

1. Start monitoring.
2. Open the **Sequence** panel and click **Record**.
3. Send set points. Each command becomes a keyframe.
4. Stop recording. The file is saved as `.fcseq.json` under `Documents\Flow Controller\sequences`
   ([`session.py:121`](flow_controller/core/session.py#L121)).

**Edit.**

| Action | Effect |
| --- | --- |
| Drag a point | move it |
| Double-click empty space | add a point |
| Right-click a point | enter its exact time, value and transition |
| Shift-click, Ctrl-click | select a continuous group; add or remove one point |
| **Smooth selected**, **Smooth whole sequence** | set the selected, or all, transitions to smooth |
| **Slower**, **Speed up** | scale every track and marker by 1.2 per click ([`qt_sequence_panel.py:1118`](flow_controller/ui/qt_sequence_panel.py#L1118)) |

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
([`qt_sidebar.py:102`](flow_controller/ui/qt_sidebar.py#L102)). Right-clicking the row offers the same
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

Code: opening check [`sequence.py:568`](flow_controller/core/sequence.py#L568), lag tolerance [`sequence.py:994`](flow_controller/core/sequence.py#L994).

<!-- code: flow_controller/core/sequence.py:568-569,994 -->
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
  ([`sequence.py:822`](flow_controller/core/sequence.py#L822),
  [`session.py:2733`](flow_controller/core/session.py#L2733)).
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
`Documents\Flow Controller` ([`session.py:126`](flow_controller/core/session.py#L126)).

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
([`qt_optimiser.py:1762`](flow_controller/ui/qt_optimiser.py#L1762)). It is a separate option from
the photo with each log, off by default and remembered. One photo is then requested as each
measurement window begins: when **Start window** starts averaging, which is after the response
delay where one applies, or when the LabVIEW `log` command arrives
([`optimiser_controller.py:387`](flow_controller/core/optimiser_controller.py#L387)).

| Case | What happens |
| --- | --- |
| The photo is transferred while its test is still pending | Its file path and the two times, requested and saved, are stored with the test as `photo` ([`optimisation.py:587`](flow_controller/core/optimisation.py#L587)). The test's entry on the lane names the file, and the CSV export has `photo_file`, `photo_requested_at` and `photo_saved_at`. |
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
([`history_export.py:151`](flow_controller/core/history_export.py#L151)), so monitoring and graph
controls stay available. **Cancel export**
([`history_export.py:166`](flow_controller/core/history_export.py#L166)) or a failure leaves an
existing destination file intact. The export holds flow data only.

### 2.6 LabVIEW UDP trigger

The application listens for two UDP datagrams, read without regard to case
([`udp_listener.py:17`](flow_controller/core/udp_listener.py#L17),
[`udp_listener.py:122`](flow_controller/core/udp_listener.py#L122)).

| Datagram | Action | Code |
| --- | --- | --- |
| `log` | start a new timestamped acquisition log; refused while a log is open | [`session.py:2899`](flow_controller/core/session.py#L2899) |
| `stop` | close the active log; with an armed optimiser test, first complete the delayed NO collection ([Section 4.10](#410-no-response-time-and-window-timing)) | [`session.py:2901`](flow_controller/core/session.py#L2901) |

The listener starts on `127.0.0.1:5056` when the application opens
([`qt_main_window.py:238`](flow_controller/ui/qt_main_window.py#L238)). Its controls are under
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
| O2 demand $o_i$, mol per mol fuel | `O2_PER_FUEL` | 2.00 | 0.50 | 0.75 | none | [`combustion.py:42`](flow_controller/domain/combustion.py#L42) |
| Lower heating value $LHV_i$, MJ kg<sup>−1</sup> | `LHV_MJ_PER_KG` | 50.0 | 120.0 | 18.6 | none | [`gas_properties.py:24`](flow_controller/domain/gas_properties.py#L24) |
| Density $\rho_i$, kg m<sup>−3</sup> | `DENSITY_KG_PER_M3` | 0.65688 | 0.08235 | 0.70352 | 1.18402 | [`gas_properties.py:31`](flow_controller/domain/gas_properties.py#L31) |
| Thermal power $k_i$, kW per SLPM | `KW_PER_SLPM` | 0.547400 | 0.164700 | 0.218091 | none | [`combustion.py:50`](flow_controller/domain/combustion.py#L50) |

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

Code: [`combustion.py:50`](flow_controller/domain/combustion.py#L50).

<!-- code: flow_controller/domain/combustion.py:50-51 -->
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

Code: oxygen sum [`combustion.py:163`](flow_controller/domain/combustion.py#L163), division by air O2 [`combustion.py:166`](flow_controller/domain/combustion.py#L166).

<!-- code: flow_controller/domain/combustion.py:163-166 -->
```python
oxygen = (O2_PER_FUEL['CH4'] * _clean(ch4_flow)
          + O2_PER_FUEL['H2'] * _clean(h2_flow)
          + O2_PER_FUEL['NH3'] * _clean(nh3_flow))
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

Code: [`combustion.py:174`](flow_controller/domain/combustion.py#L174) to [`combustion.py:178`](flow_controller/domain/combustion.py#L178).

<!-- code: flow_controller/domain/combustion.py:174-178 -->
```python
air = _clean(air_flow)
if air <= 0.0:
    return 0.0
need = self.stoich_air(nh3_flow, h2_flow, ch4_flow)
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
negative reading counts as zero flow ([`combustion.py:73`](flow_controller/domain/combustion.py#L73)).

In Staged mode the pilot fuel is added to Stage 1
([`session.py:1703`](flow_controller/core/session.py#L1703)), and the global ratio uses the fuel and air
of both stages ([`session.py:1685`](flow_controller/core/session.py#L1685)). In Standard mode all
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

Code: [`combustion.py:95`](flow_controller/domain/combustion.py#L95).

<!-- code: flow_controller/domain/combustion.py:95-96 -->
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

Code: [`combustion.py:114`](flow_controller/domain/combustion.py#L114) to [`combustion.py:115`](flow_controller/domain/combustion.py#L115).

<!-- code: flow_controller/domain/combustion.py:114-115 -->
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
| $\dot V_{tot}$ | fuel, air and non-reacting gas through the inlet, SLPM ([`combustion.py:151`](flow_controller/domain/combustion.py#L151)) |
| 60 000 | converts L min<sup>−1</sup> to m<sup>3</sup> s<sup>−1</sup> |

The inlet can also be declared as an area in mm<sup>2</sup>, for a square or other shape. Stage 2
multiplies the area of one inlet by the declared number of identical inlets
([`session.py:1815`](flow_controller/core/session.py#L1815)). Both cases reach the equation above as
the diameter of a circle with the same total area
([`session.py:1816`](flow_controller/core/session.py#L1816)).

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
gives the **lowest dry NO, corrected to a fixed dry-O2 reference**. It suggests one test at a time.
The operator always sets the flows, and the program checks the measurement before it joins the model.
It runs locally, with no API key or internet connection.

> [!TIP]
> **How to read Sections 4 and 5:** Every subsection starts with the plain-English intuition and what
> matters at the rig. Click any expandable block (**Mathematics**, **Code & constants**, **Validation
> rules**) when you want the formal equations, exact code lines, or engineering thresholds. For a
> visual, hands-on walkthrough with a live GP & noisy-EI sandbox, open
> [docs/bayesian-optimiser-guide.html](docs/bayesian-optimiser-guide.html) in any browser.

This section explains the method in the order the search runs: **variables & objective**
([4.2](#42-search-variables-and-limits)–[4.5](#45-corrected-no)), **the Bayesian core**
([4.6](#46-initial-space-filling-design)–[4.9](#49-convergence-checks-and-campaign-plan)), and
**supporting subsystems** ([4.10](#410-no-response-time-and-window-timing)–[4.12](#412-response-maps)).
[Section 5](#5-bayesian-optimiser-running-a-campaign) gives the rig procedure and saved records. The
objective is **NO**, not total NOx, and **pressure never enters the search**. A citation names the
source of a method; it does not validate this burner, analyser or implementation.

### 4.1 Campaign loop

A campaign finds low corrected NO one test at a time. First, it runs a small set of spread-out
initial tests so the model has a rough map of the operating box. After that, it fits a Gaussian
process (GP) to all completed tests and suggests the feasible condition with the highest **noisy
expected improvement**—balancing low predicted NO against unexplored uncertainty.

```mermaid
flowchart TD
    new["New campaign<br/>limits, fixed settings, plan"] --> ready{"Initial design<br/>complete?"}
    ready -- no --> fill["Space-filling point<br/>(Section 4.6)"]
    ready -- yes --> fit["Fit GP model to every completed test<br/>(Section 4.7)"]
    fit --> score["Score feasible candidates by<br/>noisy expected improvement (Section 4.8)"]
    score --> pick["Suggest the highest-scoring point"]
    fill --> targets
    pick --> targets["Operator loads flow targets<br/>and sets the rig (Section 3.5)"]
    targets --> window["Measurement window<br/>flows, NO, O2, optional pressure<br/>(Sections 4.4, 4.5, 4.10)"]
    window --> save["Save corrected NO at the<br/>measured operating point"]
    save --> readout["Update convergence readout and plan<br/>(Section 4.9)"]
    readout --> ready
```

*Figure 1. One campaign. The program computes every box except the two the operator carries out:
setting the flows and approving the result.*

The program **suggests and records**—it never sends a flow command. Each test follows seven steps:

1. **Suggest a point:** Space-filling until `initial_points` tests are complete
   ([Section 4.6](#46-initial-space-filling-design)); GP + noisy expected improvement afterwards
   ([Section 4.7](#47-gaussian-process-model), [Section 4.8](#48-noisy-expected-improvement)).
2. **Save as pending:** Stored on disk with a fresh `capture_id`. No flow changes.
3. **Load target fields:** Computes the six RQL flow targets ([Section 3.5](#35-flow-targets)) and
   fills the UI fields, setting pilot and unused lines to zero. No command is sent.
4. **Move, settle & measure:** The operator transitions the rig using the normal controls. Once
   settled, the program averages flows and NO over the measurement window
   ([Section 4.10](#410-no-response-time-and-window-timing)).
5. **Save or invalidate:** Completed tests store the *measured* operating point
   ([Section 4.4](#44-measured-operating-point)) and corrected NO
   ([Section 4.5](#45-corrected-no)). A test marked invalid stays on record and is excluded from the
   model and future pools.
6. **Optional pressure reading:** LabVIEW TDMS recordings are checked after each test and processed
   into pressure metrics whenever you choose ([Section 4.11](#411-pressure-responses)).
7. **Check convergence & plan:** The readout updates from stored diagnostics
   ([Section 4.9](#49-convergence-checks-and-campaign-plan)). Once planned tests are complete, new
   suggestions pause until the plan is extended.

Maps fitted from completed tests are for post-hoc display only and never change a suggestion
([Section 4.12](#412-response-maps)).

<details>
<summary>Code pointers for the campaign loop</summary>

- Suggestion entry point: [`bayesian.py:476`](flow_controller/domain/bayesian.py#L476)
- Save pending trial: [`optimisation.py:505`](flow_controller/core/optimisation.py#L505)
- Fill target fields (no actuation): [`optimiser_controller.py:626`](flow_controller/core/optimiser_controller.py#L626)
- Complete and commit result: [`optimisation.py:690`](flow_controller/core/optimisation.py#L690)
- Convergence readout and plan check: [`optimisation.py:346`](flow_controller/core/optimisation.py#L346), [`optimiser_controller.py:559`](flow_controller/core/optimiser_controller.py#L559)

</details>

### 4.2 Search variables and limits

An **operating point** is one set of search-variable values for a single steady test. Every campaign
always searches **3 base variables** ($x_{H2}$, $\phi_1$, $\phi_g$) and may optionally add
**throughput** (either thermal input $P$ or Stage-1 inlet bulk velocity $U_1$, never both) and/or
**Stage-1 fuel split** ($s$), giving dimension $d$ of 3, 4 or 5.

| Symbol | Name in code | Meaning | Unit | Bounds | Searched when |
| --- | --- | --- | --- | --- | --- |
| $x_{H2}$ | `h2_fraction` | H2 volume fraction of the NH3/H2 fuel | none | $0<l<h<1$ | always |
| $\phi_1$ | `phi_stage1` | Stage 1 equivalence ratio | none | $1\le l<h$ | always |
| $\phi_g$ | `phi_overall` | overall equivalence ratio | none | $0<l<h<1$ | always |
| $U_1$ | `bulk_velocity` | Stage 1 inlet bulk velocity ([Section 4.3](#43-bulk-velocity-as-the-throughput-variable)) | m s<sup>−1</sup> | $0<l<h$ | `throughput = "bulk_velocity"` |
| $P$ | `power_kw` | thermal input on lower heating value | kW | $0<l\le P_{nom}\le h$ | `optimise_power`, never with $U_1$ |
| $s$ | `split_rich` | fraction of fuel volume sent to Stage 1 | none | $0<l\le s_{nom}\le h\le1$ | `optimise_split` |

Coordinates follow the table order and skip unsearched rows; an unsearched $P$ or $s$ stays at its
fixed nominal value. A candidate is **feasible** only if all six flow targets are finite,
non-negative, and at or below each controller's **MAX FLOW**. Bounds and flow ceilings are known
equipment constraints—not learned flame-stability limits.

<details>
<summary>Details: Coordinate normalisation, fixed settings & code</summary>

Every model calculation scales each variable to the unit interval $[0, 1]$ so variables with
different units and ranges are treated symmetrically by the initial design and GP kernel:

<table>
<tr>
<td>

```math
u_j=\frac{x_j-l_j}{h_j-l_j}
```

</td>
<td>

Code: bounds span [`bayesian.py:492`](flow_controller/domain/bayesian.py#L492), measured points normalised [`bayesian.py:413`](flow_controller/domain/bayesian.py#L413).

<!-- code: flow_controller/domain/bayesian.py:492,413-414 -->
```python
lower, span = bounds[:, 0], bounds[:, 1] - bounds[:, 0]
...
x = (np.asarray([config.observed_vector(t["window"]) for t in tests], dtype=float)
     .reshape(len(tests), len(lower)) - lower) / span
```

</td>
</tr>
</table>

Code: bound checks [`bayesian.py:150`](flow_controller/domain/bayesian.py#L150), coordinate order
[`bayesian.py:139`](flow_controller/domain/bayesian.py#L139), finite non-negative targets
[`bayesian.py:215`](flow_controller/domain/bayesian.py#L215), MAX FLOW ceilings
[`bayesian.py:517`](flow_controller/domain/bayesian.py#L517).

| Name in code | Value | Meaning |
| --- | --- | --- |
| `initial_points` | $d+1$ to 100, default $2d$ | completed tests before the first model fit ([`bayesian.py:123`](flow_controller/domain/bayesian.py#L123)) |
| `inlet_area_mm2` | $0<A_1\le$ 3,141,592.6536 mm<sup>2</sup> (2 m bore) | Stage 1 inlet area, required for $U_1$ ([`bayesian.py:34`](flow_controller/domain/bayesian.py#L34)) |
| `split_rich` | default 1.0 | nominal Stage 1 fuel split |
| `reference_o2` | default 15.0 %, $0\le O_{2,ref}<20.9$ | reference O2 for corrected NO ([Section 4.5](#45-corrected-no)) |
| `window_seconds` | default 30 s, 5 to 3600 s | minimum averaging duration $W$ ([`bayesian.py:110`](flow_controller/domain/bayesian.py#L110)) |
| `power_tolerance` | default 0.03 (3 %), 0 to 0.5 | how far a measured thermal input may sit from a fixed one and still count as it ([Section 4.4](#44-measured-operating-point), [`bayesian.py:98`](flow_controller/domain/bayesian.py#L98)) |

</details>

### 4.3 Bulk velocity as the throughput variable

Instead of fixing or searching thermal input $P$, a campaign can search the **Stage-1 inlet bulk
velocity** $U_1$ (with the pilot off). In this mode, thermal input $P$ is no longer an independent
knob—it follows directly from $U_1$, the fuel blend $x_{H2}$, Stage-1 equivalence ratio $\phi_1$,
fuel split $s$, and the fixed Stage-1 inlet area $A_1$.

- $P$ rises in proportion to $U_1$.
- $P$ also rises with $\phi_1$, because a richer Stage 1 carries less air per unit fuel through the
  same inlet cross-section.
- Overall equivalence ratio $\phi_g$ only adjusts Stage-2 quench air and does not change $P$.

Targets, flow ceilings, saved records and maps all see the exact same derived $P$.

<details>
<summary>Mathematics & code: Converting between bulk velocity and thermal input</summary>

Bulk velocity at Stage-1 inlet (flows in SLPM, $A_1$ in mm<sup>2</sup>):

```math
U_1=\frac{\dot V_{NH3,1}+\dot V_{H2,1}+\dot V_{air,1}}{60\,000\times A_1\times10^{-6}}
```

Code: bulk velocity [`rql.py:64`](flow_controller/domain/rql.py#L64).

<!-- code: flow_controller/domain/rql.py:64 -->
```python
return total / 60000.0 / (float(area_mm2) * 1e-6)       # (m^3/s) / m^2
```

Converting a requested $U_1$ to the thermal input $P$ that feeds [Section 3.5](#35-flow-targets):

```math
\begin{aligned}
a_1 &= \frac{0.75\,x_{NH3}+0.50\,x_{H2}}{x_{O2,air}\,\phi_1}
\\ \dot V_{fuel,1} &= \frac{60\,000\,U_1A_1\times10^{-6}}{1+a_1}
\\ \dot V_{fuel} &= \frac{\dot V_{fuel,1}}{s}
\\ P &= \dot V_{fuel}\left(x_{NH3}k_{NH3}+x_{H2}k_{H2}\right)
\end{aligned}
```

Code: [`rql.py:82`](flow_controller/domain/rql.py#L82) to [`rql.py:86`](flow_controller/domain/rql.py#L86), called by `SearchConfig.values` [`bayesian.py:181`](flow_controller/domain/bayesian.py#L181).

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

</details>

### 4.4 Measured operating point

**Why train on measured flows?** Real mass-flow controllers settle within 1–3 % of a setpoint, not
with infinite precision. Training the GP on the **actual operating point reconstructed from the
window's mean flows** prevents small tracking offsets from biasing the surrogate.

During a measurement window, every fresh polling pass compares each flow and its reported setpoint
with its target. The tolerance is **the larger of 0.05 SLPM and 3 %** of the target unless the
operator sets another for that flow meter on the **Tolerances** tab; the choices are kept between
sessions, cannot change while a window is open, and are saved with each window.

A reading outside its tolerance **does not discard the window**. The pass is kept in the averages and
counted: the window records, for each meter that left its tolerance, how many readings were outside
and the largest offset of the flow and of the setpoint. The test in hand shows these while the window
records and after it is saved, and the operator then either saves the result or presses **Redo
window**, which drops the saved window and leaves the same test ready to measure again
([`optimiser_controller.py:1349`](flow_controller/core/optimiser_controller.py#L1349)). A pass on which a controller gives no reading
is left out of the averages and counted, and a controller communication fault is counted too
([`optimiser_controller.py:357`](flow_controller/core/optimiser_controller.py#L357)); neither ends the window, though readings that
stay away for longer than the telemetry-gap limit still do. A line outside the test, such as the
pilot, must still read zero with a zero setpoint.

A finished window is **kept at its measured condition** however far that is from the request. If a
flow falls short, the test is saved with the coordinates reconstructed from the mean meter flows,
the model is fitted there, and the next suggestion follows from it. This holds even when a
reconstructed coordinate falls outside the campaign bounds or (for fixed thermal input) measured
$P_{obs}$ differs from nominal $P$ by more than the thermal input tolerance: the test in hand and the finished test's card
name each such departure ([`optimisation.py:1496`](flow_controller/core/optimisation.py#L1496)), and suggestions themselves always
stay inside the bounds.

A fixed thermal input is a **target** with a **thermal input tolerance**, 3 % unless set otherwise.
While every completed test is within the tolerance, the input counts as the target and the model
has only the searched variables. Once a flow that fell short
has moved a test further off, the model gains a thermal-input axis ([`bayesian.py:384`](flow_controller/domain/bayesian.py#L384)): each
test sits at its measured input, expressed as a fraction off the set value, so the axis is narrow
and the test is not mistaken for one at the set input. The search does not vary this axis: every
suggestion, the value to beat and the response maps are all taken at the set input. A fixed fuel
split has no such axis, so mark a test invalid or redo its window if its split departure matters.

The thermal input tolerance belongs to the campaign and is saved in its file. Enter it as
**Thermal input tolerance (± %)** when creating the campaign, or change it for the open campaign
under **Fixed thermal input** on the **Tolerances** tab
([`optimisation.py:374`](flow_controller/core/optimisation.py#L374)); the allowed range is 0 to 50 %. A change
applies from the next suggestion and cannot be made while a window is open or a suggestion is
being calculated. Saved tests are untouched, but a test's card and the model are both judged against
the current value, so widening it can drop the thermal-input axis and narrowing it can add one. At
0 % any measurable difference adds the axis. A campaign that searches thermal input or bulk
velocity has no fixed value and does not use the setting.

<details>
<summary>Mathematics & code: Tracking tolerance and observed-point reconstruction</summary>

Per-pass flow tracking tolerance:

```math
|q-q_{target}|\le\max(a,\ r\,q_{target})
```

with defaults $a=0.05$ SLPM (`FLOW_ABS_TOL`) and $r=0.03$ (`FLOW_REL_TOL`), settable for each flow
meter within 0.001–50 SLPM and 0–50 %. Code: `flow_band` [`optimisation.py:67`](flow_controller/core/optimisation.py#L67),
applied to each pass at [`optimisation.py:1748`](flow_controller/core/optimisation.py#L1748).

<!-- code: flow_controller/core/optimisation.py:67-70,1748-1750 -->
```python
def flow_band(target, tolerance=None):
    """How far a flow may sit from ``target``: the larger of the two limits."""
    relative, absolute = tolerance or (FLOW_REL_TOL, FLOW_ABS_TOL)
    return max(absolute, relative * abs(target))
...
band = flow_band(target, self.tolerances[role])
flow_out = abs(flow_error) > band
setpoint_out = abs(setpoint_error) > (1e-6 if target == 0 else band)
```

Each flow is averaged arithmetically over at least three passes
([`optimisation.py:1781`](flow_controller/core/optimisation.py#L1781)). Reconstructed coordinates
from the means $\bar V$ (using $\dot V_{air,st}$ from
[Section 3.2](#32-stoichiometric-air-and-equivalence-ratio) and $k_i$ from
[Section 3.1](#31-standard-conditions-and-gas-properties); unsubscripted $\bar V_{NH3}$ and
$\bar V_{H2}$ sum both stages):

```math
\begin{aligned}
x_{H2,obs} &= \frac{\bar V_{H2}}{\bar V_{NH3}+\bar V_{H2}}
\\ \phi_{1,obs} &= \frac{\dot V_{air,st}(\bar V_{NH3,1},\bar V_{H2,1})}{\bar V_{air,1}}
\\ \phi_{g,obs} &= \frac{\dot V_{air,st}(\bar V_{NH3},\bar V_{H2})}{\bar V_{air,1}+\bar V_{air,2}}
\\ P_{obs} &= \sum_ik_i\bar V_i
\\ s_{obs} &= \frac{\bar V_{NH3,1}+\bar V_{H2,1}}{\bar V_{NH3}+\bar V_{H2}}
\end{aligned}
```

Code: [`optimisation.py:1348`](flow_controller/core/optimisation.py#L1348) to [`optimisation.py:1351`](flow_controller/core/optimisation.py#L1351), split [`optimisation.py:1361`](flow_controller/core/optimisation.py#L1361).

<!-- code: flow_controller/core/optimisation.py:1348-1351,1361 -->
```python
point = [h2 / (nh3 + h2),
         calc.phi(flows["nh3_rich"], flows["h2_rich"], flows["rich_air"]),
         calc.phi(nh3, h2, flows["rich_air"] + flows["lean_air"])]
return point, calc.power_kw({"NH3": nh3, "H2": h2})
...
return rich / (rich + lean)
```

In a bulk-velocity campaign, $U_{1,obs}$ applies [Section 4.3](#43-bulk-velocity-as-the-throughput-variable)
to the mean flows ([`bayesian.py:199`](flow_controller/domain/bayesian.py#L199)), ordered by
`SearchConfig.observed_vector`. Bounds departure: [`optimisation.py:1506`](flow_controller/core/optimisation.py#L1506);
fixed-power departure beyond `power_tolerance`: [`optimisation.py:1510`](flow_controller/core/optimisation.py#L1510); imported
test clipping: [`optimisation.py:712`](flow_controller/core/optimisation.py#L712) ([Section 5.7](#57-importing-earlier-tests)).

</details>

### 4.5 Corrected NO

**Why correct to a reference O2?** Without O2 correction, adding excess air would dilute exhaust NO
and fool the optimiser into thinking emissions dropped. Correcting raw dry NO to a fixed dry-O2
reference (default 15 %) puts every lean condition on a fair, dilution-free footing [[R1](#ref-r1)].

- **Species & basis:** The objective is **dry NO** only—never total NOx, NO2, N2O or NH3 slip.
  Always supply **uncorrected** dry readings.
- **High-O2 sensitivity:** As measured O2 approaches 20.9 %, the denominator shrinks and small O2
  errors are strongly amplified.
- **Uncertainty:** Only manually entered NO carries a known standard error of the mean (SEM); live
  MEXA streams omit SEM because consecutive analyser samples are autocorrelated
  ([`optimisation.py:1706`](flow_controller/core/optimisation.py#L1706)). O2 uncertainty and analyser
  bias are not propagated.

<details>
<summary>Mathematics, constants & code: O2 correction formula</summary>

```math
\begin{aligned}
F &= \frac{20.9-O_{2,ref}}{20.9-O_{2,meas}}
\\ NO_{corr} &= NO_{raw}\,F,\qquad \sigma_{corr}=\sigma_{NO}\,F
\end{aligned}
```

Code: correction factor [`bayesian.py:328`](flow_controller/domain/bayesian.py#L328), applied to NO and SEM [`bayesian.py:332`](flow_controller/domain/bayesian.py#L332).

<!-- code: flow_controller/domain/bayesian.py:328,332 -->
```python
factor = (AIR_O2 - reference) / (AIR_O2 - oxygen)
...
return no * factor, None if sem is None else sem * factor
```

| Symbol / Constant | Value | Meaning |
| --- | --- | --- |
| $NO_{raw}$ | 0 to 5000 ppm | uncorrected dry NO averaged over the window; MEXA-584L range ([`bayesian.py:324`](flow_controller/domain/bayesian.py#L324)) |
| $O_{2,meas}$, $O_{2,ref}$ | $0\le O_2<20.9$ % | dry O2 averaged over the window, and `reference_o2` ([`bayesian.py:326`](flow_controller/domain/bayesian.py#L326)) |
| $\sigma_{NO}$ | optional, $>0$ | standard error of the mean (SEM) of $NO_{raw}$, ppm |
| `O2_CORRECTION_AIR_PERCENT` | 20.9 % | [EPA reporting convention](https://www.epa.gov/sites/default/files/2017-09/documents/10-6200.pdf), separate from the physical 20.9390 % of [Section 3.1](#31-standard-conditions-and-gas-properties) ([`gas_properties.py:22`](flow_controller/domain/gas_properties.py#L22)) |

</details>

### 4.6 Initial space-filling design

Before `initial_points` (default $2d$) tests are complete, there are too few measurements to fit a
reliable GP surface. Instead, the optimiser spreads the opening tests evenly across the feasible box:

1. **Build a candidate pool:** Generates a scrambled Sobol sequence [[R4](#ref-r4), [R5](#ref-r5)]
   (a quasi-random grid that fills $d$-dimensional space far more evenly than plain random draws).
   Once at least one completed test exists, 128 local Gaussian points are also appended around the
   current lowest-NO point—maximin ignores them during the initial phase because they sit near an
   already-tried test, and they become active for fine local refinement once Bayesian search begins
   in [Section 4.8](#48-noisy-expected-improvement).
2. **Filter out duplicates and flow-ceiling violations:** Drops any candidate within $10^{-4}$
   (normalised) of any previous trial—including **invalid** tests, so a blown-out or unsafe point is
   not proposed again without polluting the model with fake emissions—and drops any point whose
   flow targets exceed a controller's **MAX FLOW**.
3. **Pick by centre-then-maximin:** Test 1 picks the feasible candidate closest to the centre of the
   box. Each subsequent initial test picks the feasible candidate **farthest from its nearest tried
   point** (Figure 2).

![Figure 2. Sobol candidate pool and the first six initial tests.](docs/figures/initial-design.svg)

*Figure 2. The initial design in two variables. The first test is the candidate nearest the centre.
Each later test is the candidate farthest from every test so far.*

<details>
<summary>Mathematics, defaults & code: Candidate pool, filtering and maximin rule</summary>

The branch applying the initial design is [`bayesian.py:546`](flow_controller/domain/bayesian.py#L546).
Candidates live in normalised $[0, 1]^d$ and convert back to physical units via:

<table>
<tr>
<td>

```math
x_j=l_j+u_j\,(h_j-l_j)
```

</td>
<td>

Code: bound arrays [`bayesian.py:492`](flow_controller/domain/bayesian.py#L492), conversion [`bayesian.py:517`](flow_controller/domain/bayesian.py#L517).

<!-- code: flow_controller/domain/bayesian.py:492,517 -->
```python
lower, span = bounds[:, 0], bounds[:, 1] - bounds[:, 0]
...
feasible_mask = config.targets_batch(lower + pool * span, limits=limits or {},
```

</td>
</tr>
</table>

Pool generation (seed $1729+n_t$, where $n_t$ is the total trial count, [`optimiser_controller.py:80`](flow_controller/core/optimiser_controller.py#L80)):

```math
\begin{aligned}
N_S &= 2^{\lceil\log_2 n_{pool}\rceil}
\\ u_k^{loc} &= \mathrm{clip}_{[0,1]}\left(u_{best}+0.08\,\xi_k\right),\qquad k=1,\ldots,128
\end{aligned}
```

- $N_S$: Sobol count; $n_{pool}$: configured pool size; $u_{best}$: normalised measured point of the lowest-NO completed test, clipped to the bounds; $\xi_k\sim\mathcal N(0,I_d)$.

Code: Sobol pool [`bayesian.py:493`](flow_controller/domain/bayesian.py#L493) to [`bayesian.py:494`](flow_controller/domain/bayesian.py#L494), best test [`bayesian.py:501`](flow_controller/domain/bayesian.py#L501), local points [`bayesian.py:504`](flow_controller/domain/bayesian.py#L504).

<!-- code: flow_controller/domain/bayesian.py:493-494,501,503-504 -->
```python
pool = qmc.Sobol(dimensions, scramble=True, seed=seed).random_base2(
    int(math.ceil(math.log2(pool_size))))
...
best = min(range(len(completed)), key=lambda i: completed[i]["result"]["corrected_no"])
...
pool = np.vstack((pool, np.clip(
    centre + rng.normal(0, .08, (128, dimensions)), 0, 1)))
```

Feasibility filter (producing the feasible pool $\mathcal F$):

```math
\begin{aligned}
\min_{v\in T}\lVert u-v\rVert_2 &> 10^{-4}
\\ Q_r\big(x(u)\big) &\le Q_r^{max}\quad\text{for every role } r \text{ with a ceiling}
\end{aligned}
```

- $T$: normalised requested points of all trials of any status, with the measured points of the completed ones; $Q_r$: flow target of role $r$ ([Section 3.5](#35-flow-targets)).

Code: tried points [`bayesian.py:507`](flow_controller/domain/bayesian.py#L507), repeat filter [`bayesian.py:514`](flow_controller/domain/bayesian.py#L514), ceiling filter [`bayesian.py:517`](flow_controller/domain/bayesian.py#L517).

<!-- code: flow_controller/domain/bayesian.py:507-508,514,517 -->
```python
tried = np.array([(np.asarray(point) - lower) / span
                  for point in [t["point"] for t in trials] + observed])
...
pool = pool[keep]
...
feasible_mask = config.targets_batch(lower + pool * span, limits=limits or {},
```

Centre and maximin selection:

```math
\begin{aligned}
u^{\ast} &= \arg\min_{u\in\mathcal F}\left\lVert u-\tfrac12\mathbf 1\right\rVert_2 && (T=\varnothing)
\\ u^{\ast} &= \arg\max_{u\in\mathcal F}\,\min_{v\in T}\lVert u-v\rVert_2 && (T\ne\varnothing)
\end{aligned}
```

Code: centre rule [`bayesian.py:550`](flow_controller/domain/bayesian.py#L550), maximin distances [`bayesian.py:548`](flow_controller/domain/bayesian.py#L548).

<!-- code: flow_controller/domain/bayesian.py:547-550 -->
```python
if len(tried):
    index = int(np.argmax(pool_distance))
else:
    index = int(np.argmin(np.linalg.norm(pool - .5, axis=1)))
```

| Name in code | Value ($d$ searched variables) | Meaning |
| --- | --- | --- |
| `initial_points` | default $2d$, allowed $d+1$ to 100 | $n_{init}$ ([`bayesian.py:120`](flow_controller/domain/bayesian.py#L120)) |
| `candidate_pool_size` | default $\max(1024,256d)$, allowed 64 to 65 536 | $n_{pool}$ ([`bayesian.py:129`](flow_controller/domain/bayesian.py#L129)) |

</details>

### 4.7 Gaussian-process model

Once the initial design is complete, the program fits a **Gaussian process (GP)** [[R9](#ref-r9)] to
every completed test. At any untested operating point, the GP predicts two numbers:

- **Predicted mean** $\bar y + s_y\mu(u)$: its best estimate of the true, noise-free corrected NO.
- **Latent uncertainty** $s_y\sigma(u)$: how unsure it is about that estimate—small near tested
  points, wide in untested gaps.

**Why Matérn-5/2 with per-variable length scales?** Combustion NO surfaces have real bends and
steep slopes along some variables (like $\phi_1$) and gentler trends along others. The Matérn-5/2
kernel [[R7](#ref-r7), [R10](#ref-r10)] allows smooth yet non-over-smoothed curves (twice
differentiable, without the unrealistic infinite smoothness of a Gaussian/RBF kernel), and fits a
separate **length scale** $\ell_j$ for every variable (Figure 3). A short $\ell_j$ means NO changes
rapidly along variable $j$; a large $\ell_j$ means variable $j$ has little effect.

**Signal vs. noise:** A fitted white-noise term $\sigma_w^2$ (plus any manually supplied SEM)
absorbs test-to-test scatter so the GP does not contort itself trying to pass exactly through noisy
readings.

![Figure 3. Matérn-5/2 correlation against distance for three length scales.](docs/figures/matern-length-scale.svg)

*Figure 3. A short length scale means NO at nearby points is only weakly related, so the model's
uncertainty grows quickly away from a test.*

<details>
<summary>Mathematics, hyperparameters & code: GP standardisation, kernel and latent posterior</summary>

Both the search and the post-hoc maps call [`bayesian.py:362`](flow_controller/domain/bayesian.py#L362).

**1. Standardising inputs and responses:** Measured coordinates ([Section 4.4](#44-measured-operating-point))
are normalised to $[0, 1]$, and corrected NO ([Section 4.5](#45-corrected-no)) is centred on its
mean $\bar y$ and divided by $s_y$ (using population standard deviation):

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

Code: inputs [`bayesian.py:554`](flow_controller/domain/bayesian.py#L554), centre [`bayesian.py:373`](flow_controller/domain/bayesian.py#L373), scaled response [`bayesian.py:380`](flow_controller/domain/bayesian.py#L380), scale [`bayesian.py:556`](flow_controller/domain/bayesian.py#L556).

<!-- code: flow_controller/domain/bayesian.py:373,380,554,556 -->
```python
centre = float(response.mean())
...
gp.fit(x, (response - centre) / scale)
...
x = model_inputs(config, completed)
...
scale = max(float(y.std()), 1.0)
```

</td>
</tr>
</table>

**2. Kernel & known observation noise:**

```math
\begin{aligned}
k(u,u') &= C\,m(r)+\sigma_w^2\,\delta_{uu'}
\\ m(r) &= \left(1+\sqrt5\,r+\tfrac53r^2\right)e^{-\sqrt5\,r}
\\ r^2 &= \sum_{j=1}^{d}\frac{(u_j-u'_j)^2}{\ell_j^2}
\end{aligned}
```

Code: kernel [`bayesian.py:374`](flow_controller/domain/bayesian.py#L374) to [`bayesian.py:375`](flow_controller/domain/bayesian.py#L375).

<!-- code: flow_controller/domain/bayesian.py:374-375 -->
```python
kernel = ConstantKernel(1.0, (1e-3, 1e3)) * Matern(
    [.3] * x.shape[1], LENGTH_SCALE_BOUNDS, nu=2.5) + WhiteKernel(.01, (1e-6, 1.0))
```

Each test's supplied standard error $s_i$ (0 when absent) adds known diagonal variance $\alpha_i$;
$C$, $\ell_j$ and $\sigma_w^2$ maximise log marginal likelihood with one random restart
([`bayesian.py:377`](flow_controller/domain/bayesian.py#L377)):

<table>
<tr>
<td>

```math
\alpha_i=\left(\frac{s_i}{s_y}\right)^2+10^{-8}
```

</td>
<td>

Code: standard errors [`bayesian.py:557`](flow_controller/domain/bayesian.py#L557), known variance [`bayesian.py:376`](flow_controller/domain/bayesian.py#L376).

<!-- code: flow_controller/domain/bayesian.py:376-377,557 -->
```python
gp = GaussianProcessRegressor(kernel=kernel, alpha=(sem / scale) ** 2 + 1e-8,
                             n_restarts_optimizer=1, random_state=seed)
...
errors = np.array([t["result"].get("corrected_sem") or 0 for t in completed])
```

</td>
</tr>
</table>

**3. Latent (noise-free) posterior:** Noise enters only through the data covariance $\Sigma$; far
from every test $\mu(u) \to 0$ (i.e. $\bar y$ in ppm).

```math
\begin{aligned}
\Sigma &= K+\sigma_w^2 I+\mathrm{diag}(\alpha)
\\ \mu(u) &= k(u)^{\mathsf T}\Sigma^{-1}\tilde y
\\ \sigma^2(u) &= \max\left(C-k(u)^{\mathsf T}\Sigma^{-1}k(u),\;0\right)
\end{aligned}
```

Code: signal part [`bayesian.py:338`](flow_controller/domain/bayesian.py#L338), Cholesky solve [`bayesian.py:340`](flow_controller/domain/bayesian.py#L340), mean [`bayesian.py:341`](flow_controller/domain/bayesian.py#L341), variance [`bayesian.py:342`](flow_controller/domain/bayesian.py#L342), wrapper [`bayesian.py:427`](flow_controller/domain/bayesian.py#L427).

<!-- code: flow_controller/domain/bayesian.py:338,340-342 -->
```python
kernel = gp.kernel_.k1
...
v_c = solve_triangular(gp.L_, cross_c.T, lower=True, check_finite=False)
mu_c = cross_c @ gp.alpha_
variance = np.maximum(kernel.diag(candidates) - np.einsum("ij,ij->j", v_c, v_c), 0.0)
```

| Name in code | Value | Meaning |
| --- | --- | --- |
| `ConstantKernel(1.0, (1e-3, 1e3))` | start 1, bounds $10^{-3}$ to $10^{3}$ | signal variance $C$ |
| `Matern([.3] * d, LENGTH_SCALE_BOUNDS, nu=2.5)` | start 0.3, bounds 0.03 to 3.0 | length scales $\ell_j$ ([`bayesian.py:44`](flow_controller/domain/bayesian.py#L44)) |
| `WhiteKernel(.01, (1e-6, 1.0))` | start 0.01, bounds $10^{-6}$ to 1 | white-noise variance $\sigma_w^2$ |
| `alpha` | $+10^{-8}$ | numerical floor on each $\alpha_i$ |
| `max(..., 1.0)` | 1 ppm | floor on $s_y$ |
| `n_restarts_optimizer` | 1 | extra random starts of the hyperparameter fit |

</details>

### 4.8 Noisy expected improvement

To choose the next test from the feasible candidate pool, the optimiser scores every candidate by
**noisy expected improvement (NEI)** [[R8](#ref-r8)] and picks the highest score.

- **Plain expected improvement (EI)** [[R6](#ref-r6)] asks: *"If the best NO so far is $b$, by how
  many ppm do we expect this candidate to beat $b$?"* It automatically balances **exploitation**
  (low predicted mean) and **exploration** (wide uncertainty) with no tuning parameter (Figure 4).
- **Why *noisy* EI?** Burner measurements are noisy, so the lowest reading seen so far might be low
  partly by chance. Treating a lucky reading as exact truth would distort the search. Instead, NEI
  draws **128 correlated "fantasies"** of what the true noise-free NO could be at all tested points,
  computes conditional EI for each fantasy, and averages the 128 scores.

![Figure 4. A one-variable example of the model and the expected-improvement score.](docs/figures/gp-and-ei.svg)

*Figure 4. A one-variable example computed by the application's own functions. The score is high
where the mean is low or the uncertainty is wide, and falls to zero at points already tested.*

<details>
<summary>Mathematics & code: Monte Carlo fantasies, Cholesky shortcut and NEI score</summary>

All equations below are in the standardised units of [Section 4.7](#47-gaussian-process-model).

**(a) Expected improvement with a known best value $b$:**

```math
\begin{aligned}
\mathrm{EI} &= (b-\mu)\,\Phi(z)+\sigma\,\varphi(z)
\\ z &= \frac{b-\mu}{\sigma}
\end{aligned}
```

- $\Phi$, $\varphi$: standard normal CDF and PDF. Code: closed form [`bayesian.py:465`](flow_controller/domain/bayesian.py#L465) (evaluated per fantasy in step (d)).

<!-- code: flow_controller/domain/bayesian.py:465 -->
```python
ei = improvement * ndtr(z) + sigma[None, :] * np.exp(-0.5 * z * z) * inv_sqrt_2pi
```

**(b) Joint latent posterior at the distinct tested conditions $B$:**

```math
f_B\sim\mathcal N\left(\mu_B,\,K_{BB}\right)
```

Code: tested conditions [`bayesian.py:564`](flow_controller/domain/bayesian.py#L564), posterior blocks [`bayesian.py:443`](flow_controller/domain/bayesian.py#L443).

<!-- code: flow_controller/domain/bayesian.py:443,564 -->
```python
mu_b, mu_c, cov_b, cov_bc, var_c = _latent_posterior(
...
tested, unique_idx = np.unique(x, axis=0, return_index=True)
```

**(c) Drawing $M=128$ baseline fantasies:**

```math
\begin{aligned}
\epsilon &= \max\left(10^{-10},\;10^{-8}\max_i(K_{BB})_{ii}\right)
\\ LL^{\mathsf T} &= K_{BB}+\epsilon I
\\ f_B^{(m)} &= \mu_B+L\,\xi^{(m)},\qquad \xi^{(m)}\sim\mathcal N(0,I),\quad m=1,\ldots,M
\end{aligned}
```

Code: jitter [`bayesian.py:445`](flow_controller/domain/bayesian.py#L445), Cholesky factor [`bayesian.py:446`](flow_controller/domain/bayesian.py#L446), draws [`bayesian.py:448`](flow_controller/domain/bayesian.py#L448).

<!-- code: flow_controller/domain/bayesian.py:445-446,448 -->
```python
jitter = max(1e-10, float(np.max(np.diag(cov_b))) * 1e-8)
chol = np.linalg.cholesky(cov_b + np.eye(len(baseline)) * jitter)
...
fantasies = mu_b[:, None] + chol @ z_draws
```

**(d) Candidate prediction conditioned on fantasy $m$:**

```math
\begin{aligned}
U &= L^{-1}K_{Bc} && \bigl(\text{so } W=(K_{BB}+\epsilon I)^{-1}K_{Bc}=L^{-\mathsf T}U\bigr)
\\ \mu_c^{(m)} &= \mu_c+\left(f_B^{(m)}-\mu_B\right)^{\mathsf T}W = \mu_c+\left(\xi^{(m)}\right)^{\mathsf T}U
\\ \sigma_c^2 &= \max\left(\sigma^2(c)-K_{cB}W,\;10^{-12}\right) = \max\left(\sigma^2(c)-\lVert U_c\rVert_2^2,\;10^{-12}\right)
\\ \Delta^{(m)} &= \min_i f_{B,i}^{(m)}-\mu_c^{(m)},\qquad z^{(m)} = \Delta^{(m)}/\sigma_c
\\ \mathrm{EI}^{(m)}(c) &= \Delta^{(m)}\,\Phi\big(z^{(m)}\big)+\sigma_c\,\varphi\big(z^{(m)}\big)
\end{aligned}
```

Using $U = L^{-1}K_{Bc}$ avoids forming $W$ explicitly: because $f_B^{(m)}-\mu_B = L\xi^{(m)}$, the
factor $L^{\mathsf T}$ cancels $L^{-\mathsf T}$ directly (`z_draws_t @ u_blk` in code), and
$K_{cB}W = U^{\mathsf T}U$ (`np.einsum("ij,ij->j", u_blk, u_blk)`).

Code: triangular solve [`bayesian.py:450`](flow_controller/domain/bayesian.py#L450), conditional mean [`bayesian.py:461`](flow_controller/domain/bayesian.py#L461), conditional SD [`bayesian.py:462`](flow_controller/domain/bayesian.py#L462), improvement [`bayesian.py:463`](flow_controller/domain/bayesian.py#L463), standardised gain [`bayesian.py:464`](flow_controller/domain/bayesian.py#L464).

<!-- code: flow_controller/domain/bayesian.py:450,461-464 -->
```python
u = solve_triangular(chol, cov_bc, lower=True, check_finite=False)
...
means = mu_blk[None, :] + z_draws_t @ u_blk
sigma = np.sqrt(np.maximum(var_blk - np.einsum("ij,ij->j", u_blk, u_blk), 1e-12))
improvement = min_fantasy - means
z = improvement / sigma[None, :]
```

**(e) Average across fantasies & pick the winner:**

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

Code: average over fantasies [`bayesian.py:466`](flow_controller/domain/bayesian.py#L466), choice [`bayesian.py:569`](flow_controller/domain/bayesian.py#L569).

<!-- code: flow_controller/domain/bayesian.py:466,569 -->
```python
ei_out[start:stop] = np.maximum(ei.mean(axis=0), 0.0)
...
index = int(np.argmax(acquisition))
```

</td>
</tr>
</table>

Values saved on the suggestion (in ppm) and constants:

| Key / Constant | Value | Meaning / Code |
| --- | --- | --- |
| `expected_improvement` | $s_y \mathrm{NEI}(u_{next})$ | expected gain in ppm ([`bayesian.py:588`](flow_controller/domain/bayesian.py#L588)) |
| `predicted_no` | $\bar y+s_y\mu_c$ | predicted latent mean ([`bayesian.py:586`](flow_controller/domain/bayesian.py#L586)) |
| `latent_sd` | $s_y\sigma(c)$ | unconditional latent SD, not $\sigma_c$ ([`bayesian.py:587`](flow_controller/domain/bayesian.py#L587)) |
| `MONTE_CARLO_DRAWS` | 128 | number of fantasies $M$ ([`bayesian.py:54`](flow_controller/domain/bayesian.py#L54)) |
| `jitter` | $\max(10^{-10},10^{-8}\max_i(K_{BB})_{ii})$ | diagonal jitter on $K_{BB}$ |
| variance floor | $10^{-12}$ | lower limit on $\sigma_c^2$ |

This follows Letham et al. [[R8](#ref-r8)] with ordinary Monte Carlo draws, no outcome constraints
and a finite candidate pool.

</details>

### 4.9 Convergence checks and campaign plan

No finite number of tests can *prove* a global minimum. The convergence readout is a **stopping
guide**—it never stops the campaign automatically—telling you whether there is any remaining
evidence of a better operating region.

A campaign reports **Converged** only when **all four checks pass simultaneously** across the last
$m$ model suggestions (default $m = 3$), judged against a noise-aware threshold $T$ (the larger of
the smallest improvement that matters, default 1 ppm, and the measurement noise SD):

1. **Small expected improvement:** The optimiser no longer expects more than $T$ ppm of gain.
2. **No hidden valley elsewhere:** Nowhere away from the best point (outside 15 % of any variable's
   range) does the model's optimistic lower confidence bound ($\mu - 2\sigma$) beat the current best
   estimate by more than $T$ ppm.
3. **Stable winner:** The model's best point has stopped moving (shifted by at most 5 % of any
   variable's range).
4. **Enough data:** At least $n_{min}$ tests are completed (default $\max(5d, n_{init})$).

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

*Figure 5. The four states of the convergence readout. $m$ is the number of consecutive suggestions
set in the plan (default 3).*

Separately, the **campaign plan** sets a budget $N$ of new tests on the rig (imported tests do not
consume the budget). When $N$ is reached, new suggestions pause so you can review the convergence
readout and either stop or click **Extend plan**.

<details>
<summary>Mathematics, diagnostics, warnings & code: Convergence and plan rules</summary>

#### Diagnostics stored with each suggestion

Computed right after NEI with no extra random draws (so they never affect the chosen point):

| Key | Equation | Code |
| --- | --- | --- |
| `best_model_point` | $x_b=l+u_b\odot(h-l)$, with $u_b=\arg\min_{u\in B}\mu(u)$ | [`bayesian.py:570`](flow_controller/domain/bayesian.py#L570) |
| `best_model_no` | $\hat y_b=\bar y+s_y \mu(u_b)$ | [`bayesian.py:576`](flow_controller/domain/bayesian.py#L576) |
| `lowest_lcb_elsewhere` | $L=\min\left[\bar y+s_y\big(\mu(u)-\kappa \sigma(u)\big)\right]$ over $u\in\mathcal F$ with $\max_j\lvert u_j-u_{b,j}\rvert>\rho$; null if none | [`bayesian.py:573`](flow_controller/domain/bayesian.py#L573), [`bayesian.py:574`](flow_controller/domain/bayesian.py#L574) |
| `noise_sd_ppm` | $\hat\sigma_{fit}=s_y \sigma_w$ | [`bayesian.py:581`](flow_controller/domain/bayesian.py#L581) |
| `matern_length_scales` | $\ell_1,\ldots,\ell_d$ | [`bayesian.py:585`](flow_controller/domain/bayesian.py#L585) |
| `thermal_input_length_scale` | length scale of the thermal-input axis, in fractions of the set input; only when the model has that axis ([Section 4.4](#44-measured-operating-point)) | [`bayesian.py:583`](flow_controller/domain/bayesian.py#L583) |
| `thermal_input_tolerance` | the campaign's `power_tolerance` when this model was fitted, kept because it can change during a campaign; only when the model has the thermal-input axis | [`bayesian.py:595`](flow_controller/domain/bayesian.py#L595) |

The best point is always a tested condition. Multiplier $\kappa=2$ ([`bayesian.py:47`](flow_controller/domain/bayesian.py#L47)); exclusion radius $\rho=0.15$ ([`bayesian.py:48`](flow_controller/domain/bayesian.py#L48)).

#### Noise estimate and threshold

Pooled standard deviation over repeat groups ($\nu \ge 2$ degrees of freedom) takes precedence over
the GP's fitted white noise:

```math
\begin{aligned}
\hat\sigma_{rep} &= \sqrt{\frac{1}{\nu}\sum_r\sum_{i=1}^{n_r}\left(y_{r,i}-\bar y_r\right)^2}
\\ \nu &= \sum_r(n_r-1)
\\ \hat\sigma &= \begin{cases}\hat\sigma_{rep}, & \nu\ge2\\ \hat\sigma_{fit}\ \text{of the latest considered suggestion}, & \text{otherwise}\end{cases}
\\ T &= \max\left(\Delta_{min},\,\hat\sigma\right)
\end{aligned}
```

- $r$: a replicate group (an original completed test plus its completed repeats; repeats of repeats join the original's group). $\hat\sigma=0$ if neither estimate exists.

Code: pooled SD [`convergence.py:123`](flow_controller/domain/convergence.py#L123), replicate rule [`convergence.py:220`](flow_controller/domain/convergence.py#L220), fitted fallback [`convergence.py:223`](flow_controller/domain/convergence.py#L223), threshold [`convergence.py:225`](flow_controller/domain/convergence.py#L225).

<!-- code: flow_controller/domain/convergence.py:118-123,219-225 -->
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

#### Formal checks, states and advisory warnings

Considered suggestions are trials of any status carrying finite `expected_improvement` ($\ge 0$),
`best_model_no`, `best_model_point` and finite-or-null `lowest_lcb_elsewhere`
([`convergence.py:134`](flow_controller/domain/convergence.py#L134)). Over the last $m$ considered
suggestions ($i=1,\ldots,m$, with $i=m$ the latest); exact equality passes:

| Check | Passes when | Constant | Code |
| --- | --- | --- | --- |
| 1. Small expected improvement | $\mathrm{EI}_i\le T$ for every $i$ | $\Delta_{min}=1$ ppm ([`convergence.py:27`](flow_controller/domain/convergence.py#L27)) | [`convergence.py:236`](flow_controller/domain/convergence.py#L236) |
| 2. No better region elsewhere | $L_i\ge\hat y_{b,i}-T$, or $L_i$ null, for every $i$ | $\kappa=2$, $\rho=0.15$ | [`convergence.py:242`](flow_controller/domain/convergence.py#L242) |
| 3. Stable best point | $D=\max_i\max_j\lvert x_{b,i,j}-x_{b,m,j}\rvert/(h_j-l_j)\le0.05$ | 0.05 ([`convergence.py:34`](flow_controller/domain/convergence.py#L34)) | [`convergence.py:257`](flow_controller/domain/convergence.py#L257), [`convergence.py:261`](flow_controller/domain/convergence.py#L261) |
| 4. Enough tests | $n_a\ge n_{min}$ (all completed tests, imports included) | $n_{min}=\max(5d,n_{init})$ ([`convergence.py:32`](flow_controller/domain/convergence.py#L32)) | [`convergence.py:267`](flow_controller/domain/convergence.py#L267) |

States: `initial_design` ($n_a<n_{init}$, [`convergence.py:198`](flow_controller/domain/convergence.py#L198)),
`insufficient` (fewer than $m$ considered suggestions, [`convergence.py:210`](flow_controller/domain/convergence.py#L210)),
`converged` / `not_converged` ([`convergence.py:270`](flow_controller/domain/convergence.py#L270)).

Advisory warnings (from the latest considered suggestion; never change the state):

| Condition | Constant | Code |
| --- | --- | --- |
| Best point within $0.02(h_j-l_j)$ of a bound of any variable | `BOUND_TOLERANCE = 0.02` | [`convergence.py:154`](flow_controller/domain/convergence.py#L154), [`convergence.py:157`](flow_controller/domain/convergence.py#L157) |
| $\ell_j\ge0.999\times3.0$: variable treated as having almost no effect | upper length-scale bound | [`convergence.py:164`](flow_controller/domain/convergence.py#L164) |
| Noise not taken from replicates ($\nu<2$) | $\nu\ge2$ needed | [`convergence.py:167`](flow_controller/domain/convergence.py#L167) |
| Converged: repeat the best test 2 to 3 times and test away from it | none | [`convergence.py:169`](flow_controller/domain/convergence.py#L169) |

#### Campaign plan & extensions

Validated by [`optimisation.py:121`](flow_controller/core/optimisation.py#L121):

| Key | Symbol | Default | Allowed |
| --- | --- | --- | --- |
| `planned_tests` | $N$ | $10d$ in dialog ([`qt_optimiser.py:612`](flow_controller/ui/qt_optimiser.py#L612)); null in `default_plan` | null, or $n_{init}$ to 500 and $\ge n_{min}$ |
| `min_tests` | $n_{min}$ | $\max(5d,n_{init})$ ([`convergence.py:42`](flow_controller/domain/convergence.py#L42)) | $n_{init}$ to 500 |
| `min_improvement_ppm` | $\Delta_{min}$ | 1 ppm | above 0, at most 5000 ppm |
| `consecutive` | $m$ | 3 ([`convergence.py:28`](flow_controller/domain/convergence.py#L28)) | 1 to 20 |

When the plan is reached ($n_c \ge N$, counting only this campaign's own completed tests), new
suggestions are refused until extended by $k \ge 1$; repeats and invalidation still work.

```math
\begin{aligned}
\text{plan reached} &\iff N\ne\text{null}\ \text{and}\ n_c\ge N
\\ N' &= \max(N,\,n_c)+k
\\ N' &\le 500
\end{aligned}
```

Code: own completed tests [`optimisation.py:334`](flow_controller/core/optimisation.py#L334), plan reached [`optimisation.py:344`](flow_controller/core/optimisation.py#L344), refusal [`optimiser_controller.py:559`](flow_controller/core/optimiser_controller.py#L559), extension base [`optimisation.py:358`](flow_controller/core/optimisation.py#L358), new total [`optimisation.py:359`](flow_controller/core/optimisation.py#L359), limit [`optimisation.py:360`](flow_controller/core/optimisation.py#L360).

<!-- code: flow_controller/core/optimisation.py:334-335,344,358-362; flow_controller/core/optimiser_controller.py:560-563 -->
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

$N'$ is validated like a new plan and logged with the convergence state at that moment.

</details>

### 4.10 NO response time and window timing

Because exhaust gas must travel through the burner, sample line, conditioning train and MEXA
analyser before a flow change appears in the NO reading [[R2](#ref-r2), [R3](#ref-r3)], the
**NO response-time test** ([Section 5.5](#55-no-response-time-test)) steps the rig from condition A
to condition B and measures a conservative delay $d$ (1.25× the measured flow-to-stable time,
rounded up to 5 s). With no selected calibration or with manual NO entry, $d=0$
([`optimisation.py:487`](flow_controller/core/optimisation.py#L487)).

![Figure 6. Timing of the flow, pressure and NO intervals for the two ways of starting a window.](docs/figures/window-timing.svg)

*Figure 6. Where the averaging intervals sit. $d$ is the response delay of the selected
response-time run and $W$ is the campaign's measurement window.*

- **Manual `Start window` (Figure 6a):** Once all flows are in tolerance, the app waits out delay
  $d$ (checking telemetry freshness) and then averages flow and NO together over at least $W$
  ([`optimiser_controller.py:1198`](flow_controller/core/optimiser_controller.py#L1198)).
- **LabVIEW `log`/`stop` trigger (Figure 6b):** Pressure recording starts immediately at `log`
  ($t_0$) and stops at `stop` ($t_1$), while the delayed NO average begins at $t_0+d$ and runs until
  both $t_1+d$ and $t_0+d+W$ are covered. **Hold the burner steady after `stop`** until the app
  finishes the delayed NO tail (for example, a 2 s pressure recording with $d=10$ s and $W=30$ s
  runs 38 s past `stop`). Captures longer than one hour are discarded
  ([`optimiser_controller.py:1254`](flow_controller/core/optimiser_controller.py#L1254)).

<details>
<summary>Details: Exact LabVIEW interval rules, step-response equations & ResponseCriteria table</summary>

#### LabVIEW trigger timing sequence (Figure 6b)

1. `log` arrives at $t_0$: flow averaging and pressure recording start; NO window start is fixed at
   $t_0+d$ ([`optimiser_controller.py:820`](flow_controller/core/optimiser_controller.py#L820)).
2. `stop` arrives at $t_1$: pressure recording ends ($t_1-t_0 \ge$ `min_recording_s`). The burner
   must hold the condition through a tail of at least $\max(d,\ t_0+d+W-t_1)$
   ([`optimiser_controller.py:835`](flow_controller/core/optimiser_controller.py#L835)).
3. The window finishes at the first flow pass $t_e \ge \max(t_1+d,\ t_0+d+W)$ with $t_e-t_0 \ge W$
   and at least three MEXA samples in $[t_0+d,t_e]$ spanning $W$
   ([`optimiser_controller.py:855`](flow_controller/core/optimiser_controller.py#L855)).
4. Flow average covers $[t_0,t_e]$; NO/O2 average covers $[t_0+d,t_e]$
   ([`optimiser_controller.py:1289`](flow_controller/core/optimiser_controller.py#L1289)).
5. The pressure (TDMS) file is matched to $[t_0,t_1]$ within 2 s
   ([`tdms_capture.py:268`](flow_controller/domain/tdms_capture.py#L268)).

#### Step-response equations (A → B calibration)

**1. Window statistics** over $n$ accepted samples $(t_i, y_i)$ ($T$ is window span, $m$ is slope in ppm s<sup>−1</sup>):

<table>
<tr>
<td>

```math
\begin{aligned}
\bar y &= \frac1n\sum_iy_i
\\ s &= \sqrt{\frac{1}{n-1}\sum_i(y_i-\bar y)^2}
\\ m &= \frac{\sum_i(t_i-\bar t)(y_i-\bar y)}{\sum_i(t_i-\bar t)^2}
\\ f &= \sqrt{\frac{1}{n-2}\sum_i\bigl(y_i-\bar y-m(t_i-\bar t)\bigr)^2}
\end{aligned}
```

</td>
<td>

Code: mean [`analyser_response.py:225`](flow_controller/domain/analyser_response.py#L225), SD [`analyser_response.py:226`](flow_controller/domain/analyser_response.py#L226), slope [`analyser_response.py:229`](flow_controller/domain/analyser_response.py#L229), fluctuation [`analyser_response.py:234`](flow_controller/domain/analyser_response.py#L234).

<!-- code: flow_controller/domain/analyser_response.py:225-226,229-234 -->
```python
mean = statistics.fmean(values)
sd = statistics.stdev(values) if len(values) >= 2 else 0.0
...
slope = (sum((time - time_mean) * (value - mean)
             for time, value in zip(times, values)) / denominator
         if denominator else 0.0)
residual = sum((value - mean - slope * (time - time_mean)) ** 2
               for time, value in zip(times, values))
fluctuation = math.sqrt(residual / (len(values) - 2)) if len(values) > 2 else 0.0
```

</td>
</tr>
</table>

**2. Baseline A is ready** (last 30 s of samples):

```math
\begin{aligned}
n_A &\ge 6
\\ T_A &\ge 15\ \mathrm{s}
\\ |m_A|\,T_A &\le \max\bigl(1,\ 0.02\max(|\bar y_A|,10)\bigr)\ \mathrm{ppm}
\end{aligned}
```

Code: drift test [`analyser_response.py:412`](flow_controller/domain/analyser_response.py#L412).

<!-- code: flow_controller/domain/analyser_response.py:411-412 -->
```python
drift = metrics.drift_ppm
stable = drift <= drift_band
```

**3. Departure and change time $t_c$** (B commanded at $t_{cmd}$; first of three consecutive samples beyond $\bar y_A \pm D_A$ on the same side):

```math
D_A=\max\bigl(2,\ 4s_A,\ 0.02\max(|\bar y_A|,10)\bigr)\ \mathrm{ppm}
```

If fluctuation carried NO the wrong way first, $t_c$ is instead the first sustained crossing of the
threshold towards B. It is never later than the plateau start $t_s$.

Code: threshold [`analyser_response.py:299`](flow_controller/domain/analyser_response.py#L299), change time [`analyser_response.py:441`](flow_controller/domain/analyser_response.py#L441), its cap [`analyser_response.py:575`](flow_controller/domain/analyser_response.py#L575).

<!-- code: flow_controller/domain/analyser_response.py:297-302,441 -->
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

**4. Final plateau B and crossing times** (from the last reading at or before $T_{need}$ ago to the newest, so $T_B \ge T_{need} \ge 20$ s at any analyser cadence; $n_B \ge 6$; tested after B flows stay in [Section 4.4](#44-measured-operating-point) tolerance for 3 s; ISO 8178-1 [[R11](#ref-r11)] defines $t_{10},t_{50},t_{90}$ for probe gas steps, whereas this test steps the burner):

A flame's NO never holds still, so the test judges its average level and not its scatter. Readings
within about $\tau = 5$ s of each other rise and fall together, so an average over $T_B$ holds about
$T_B/\tau$ independent readings. The plateau is averaged until the standard error of its mean is
within $E$:

```math
\begin{aligned}
\Delta &= \bar y_B-\bar y_A,\qquad |\Delta|\ge D_A
\\ E &= \max(0.5,\ 0.025|\Delta|)\ \mathrm{ppm}
\\ \frac{f_B}{\sqrt{T_B/\tau}} &\le E \quad\Longleftrightarrow\quad T_B\ge \tau\,(f_B/E)^2
\\ T_{need} &= \max\bigl(20,\ \tau\,(f_B/E)^2\bigr)\le 300\ \mathrm{s}
\\ |m_B|\,T_B &\le \max(1.5,\ 0.05|\Delta|)\ \mathrm{ppm}
\\ y_p &= \bar y_A+p\Delta,\qquad p\in\{0.1,0.5,0.9\}
\\ t_{10\text{-}90} &= t_{90}-t_{10}
\end{aligned}
```

- The drift limit $\max(1.5,\ 0.05|\Delta|)$ is the default. Set in ppm, it is exactly the value entered, whatever $\Delta$ is.
- Fluctuation up to 5 % of the step needs only 20 s; 10 % needs 80 s. Above about 19 % the 300 s limit is passed: put A and B further apart, or allow a longer average (600 s reaches about 27 %).
- Once found, the plateau keeps its start and must pass the same tests with every new reading for 10 s more, in case fluctuation only hid a trend for a moment. If it fails, the search starts again. Window B is the whole of it, so a quiet run averages about 30 s.
- Stability onset $t_s$ is the first sample of accepted window B; $t_{10}, t_{50}, t_{90}$ run from $t_{cmd}$ to the first of three consecutive samples at or past $y_p$.
- A run that needed more than 20 s of averaging is stored with a note to repeat it: its crossing times and plateau start are less certain.

Code: allowed error $E$ [`analyser_response.py:466`](flow_controller/domain/analyser_response.py#L466), averaging needed [`analyser_response.py:468`](flow_controller/domain/analyser_response.py#L468), drift limit [`analyser_response.py:474`](flow_controller/domain/analyser_response.py#L474), drift test [`analyser_response.py:521`](flow_controller/domain/analyser_response.py#L521), 10 s hold [`analyser_response.py:548`](flow_controller/domain/analyser_response.py#L548), rise time [`analyser_response.py:580`](flow_controller/domain/analyser_response.py#L580), crossing level [`analyser_response.py:615`](flow_controller/domain/analyser_response.py#L615).

<!-- code: flow_controller/domain/analyser_response.py:466-469,474-475,521,548,580-581,615 -->
```python
allowed = max(c.stable_mean_error_abs_ppm,
              c.stable_mean_error_rel_amplitude * abs(amplitude))
return max(c.stable_window_s,
           c.fluctuation_correlation_s * (final.fluctuation_ppm / allowed) ** 2)
...
return max(self.criteria.stable_drift_abs_ppm,
           self.criteria.stable_drift_rel_amplitude * abs(amplitude))
...
if final.drift_ppm > limit:
...
if held < self.criteria.stable_confirm_s:
...
rise = (elapsed[2] - elapsed[0]
        if elapsed[0] is not None and elapsed[2] is not None else None)
...
target = self._baseline.mean_ppm + fraction * amplitude
```

**5. Recommended delay** ($\lceil z\rceil_5$ rounds $z$ up to a multiple of 5 s; $t_f$ is the start of the 3 s settled-flow hold; $\delta t$ is median sample interval):

```math
d=\min\Bigl(3600,\ \max\bigl(5,\ \bigl\lceil1.25\max\bigl(\max(0,t_s-t_f),\ \delta t\bigr)\bigr\rceil_5\bigr)\Bigr)\ \mathrm{s}
```

Code: settled-flow time [`analyser_response_controller.py:417`](flow_controller/core/analyser_response_controller.py#L417), sample interval [`analyser_response.py:565`](flow_controller/domain/analyser_response.py#L565), delay [`analyser_response.py:192`](flow_controller/domain/analyser_response.py#L192) to [`analyser_response.py:198`](flow_controller/domain/analyser_response.py#L198).

<!-- code: flow_controller/core/analyser_response_controller.py:417; flow_controller/domain/analyser_response.py:192-201,565 -->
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

| Quantity | `ResponseCriteria` field | Value |
| --- | --- | --- |
| baseline window / min samples / min span | `baseline_window_s`, `baseline_min_samples`, `baseline_min_span_s` | 30 s, 6, 15 s |
| baseline drift, absolute / relative / floor | `baseline_drift_abs_ppm`, `baseline_drift_rel`, `relative_mean_floor_ppm` | 1 ppm, 2 %, 10 ppm |
| departure, absolute / SD multiple / relative / streak | `departure_abs_ppm`, `departure_sd_multiplier`, `departure_rel`, `departure_samples` | 2 ppm, 4, 2 %, 3 |
| final window, shortest / longest / min samples / hold | `stable_window_s`, `stable_window_max_s`, `stable_min_samples`, `stable_confirm_s` | 20 s, 300 s, 6, 10 s |
| plateau drift, absolute / relative | `stable_drift_abs_ppm`, `stable_drift_rel_amplitude` | 1.5 ppm, 5 % |
| plateau drift when set in ppm | `stable_drift_unit`, `stable_drift_ppm` | off (`percent`), 1.5 ppm |
| error of the plateau mean, absolute / relative / correlation time | `stable_mean_error_abs_ppm`, `stable_mean_error_rel_amplitude`, `fluctuation_correlation_s` | 0.5 ppm, 2.5 %, 5 s |
| settled-flow hold | `FLOW_STABLE_HOLD_S` | 3 s |
| longest flow overshoot of a line B changes | `FLOW_OVERSHOOT_S` | 30 s |
| largest sample gap / timeout / sample cap | `max_gap_s`, `timeout_s`, `max_samples` | 5 s, 900 s, 4000 |
| delay margin / rounding / bounds | `recommendation_factor`, `recommendation_quantum_s`, `recommendation_min_s`, `recommendation_max_s` | 1.25, 5 s, 5 s to 3600 s |

A run fails on a larger sample gap, after the timeout or at the sample cap. These thresholds are
local engineering choices. The table gives the defaults: the plateau drift (as a percentage or in ppm), the
longest final window and the hold can be changed on the Response time tab ([Section 5.5](#55-no-response-time-test));
the rest are fixed.

</details>

### 4.11 Pressure responses

A test can carry dynamic pressure results from one or two transducers, used purely for the
post-hoc maps of [Section 4.12](#412-response-maps). **Pressure never steers the search.** During a
test the app only verifies that LabVIEW wrote the TDMS file; heavy waveform processing runs later
when you click **Read pressure recordings** ([Section 5.6](#56-maps-tab)).

For each transducer, raw samples are linearly calibrated to Pascals, mean-subtracted, and
summarised by two metrics:
- **Broadband RMS** ($p_{rms}$, `rms_pa`): overall pressure fluctuation magnitude.
- **Dominant spectral amplitude & frequency** ($A_{dom}$, `dominant_amplitude_pa` and `dominant_frequency_hz`): strongest tone in the Welch power spectrum within the configured frequency band.

<details>
<summary>Mathematics, defaults & code: Pressure calibration, RMS and Welch spectrum</summary>

Calibration and mean removal ($r_i$ raw sample, $a$ scale in Pa/unit, $b$ offset in Pa):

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

Saved metrics per transducer:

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

| Symbol | Key in record | What it is | Code |
| --- | --- | --- | --- |
| $p_{rms}$ | `rms_pa` | RMS of $p'$ (scaled by `peak` to avoid overflow) | [`pressure.py:443`](flow_controller/domain/pressure.py#L443) |
| $A_{dom}$, $f_{k^{\ast}}$ | `dominant_amplitude_pa`, `dominant_frequency_hz` | strongest in-band Welch spectrum bin (Pa RMS) and its frequency | [`pressure.py:424`](flow_controller/domain/pressure.py#L424) |

$S_k$ is the one-sided Welch power spectrum (Pa<sup>2</sup>) over overlapping segments of $L$ samples
with overlap $L_o$, each mean-removed, multiplied by a periodic flat-top window $w_n$ and scaled by
$(\sum_n w_n)^{-2}$ ([`pressure.py:393`](flow_controller/domain/pressure.py#L393)). The band
$[f_{lo},f_{hi}]$ limits only the peak search and does not filter $p_{rms}$. Optional
`rms_window_sd_pa` is the population SD of $p_{rms}$ over $\lfloor N/L\rfloor$ non-overlapping
segments (0 with fewer than two, [`pressure.py:445`](flow_controller/domain/pressure.py#L445))—not a
standard error.

| Name in code | Default | Meaning |
| --- | --- | --- |
| `segment_samples` | 4096 | Welch segment length $L$ ([`tdms_capture.py:77`](flow_controller/domain/tdms_capture.py#L77)) |
| `overlap_samples` | 2048 | segment overlap $L_o$ ([`tdms_capture.py:78`](flow_controller/domain/tdms_capture.py#L78)) |
| `band_low_hz`, `band_high_hz` | 0 Hz, Nyquist | band $[f_{lo},f_{hi}]$ |
| `min_recording_s` | 1 s | shortest accepted recording ([`tdms_capture.py:69`](flow_controller/domain/tdms_capture.py#L69)) |

</details>

### 4.12 Response maps

After the initial design is complete, the **Maps** tab ([Section 5.6](#56-maps-tab)) fits
independent GP models (same Matérn-5/2 setup as [Section 4.7](#47-gaussian-process-model), seed 0)
for display only. `suggest` never calls them, so maps never influence which test is proposed.

- **NO map:** Fitted to every completed test (imports included).
- **Pressure maps:** Drawn once at least `initial_points` completed tests have attached pressure
  results. One transducer gives one map; two transducers give three maps (`pressure_1`, `pressure_2`,
  and `pressure_larger`, fitted to the larger reading at each test).

<details>
<summary>Mathematics & code: Pressure standardisation and dual-transducer max</summary>

Code: fit [`response_maps.py:137`](flow_controller/domain/response_maps.py#L137), prediction [`response_maps.py:138`](flow_controller/domain/response_maps.py#L138).

| Map | Tests used | Scale and noise | Code |
| --- | --- | --- | --- |
| NO | all completed tests (at least $n_{init}$) | $s_y$ and SEMs as in Section 4.7 | [`response_maps.py:96`](flow_controller/domain/response_maps.py#L96), [`response_maps.py:118`](flow_controller/domain/response_maps.py#L118) |
| Pressure | completed tests with pressure (at least $n_{init}$) | $s_P$ below; no SEM, all noise fitted | [`response_maps.py:120`](flow_controller/domain/response_maps.py#L120), [`response_maps.py:130`](flow_controller/domain/response_maps.py#L130) |

Scale $s_P$ has no 1 Pa floor when $\mathrm{std}(P)>0$, so rescaling units leaves the map invariant:

```math
s_P=\begin{cases}\mathrm{std}(P), & \mathrm{std}(P)>0
\\ \max\left(\lvert\bar P\rvert,\,1\ \mathrm{Pa}\right), & \mathrm{std}(P)=0\end{cases}
```

Code: pressure scale [`response_maps.py:129`](flow_controller/domain/response_maps.py#L129).

<!-- code: flow_controller/domain/response_maps.py:129 -->
```python
scale = float(column.std()) or max(abs(float(column.mean())), 1.0)
```

For two transducers, the third map fits $P_{max,i}$ directly (so it need not equal the pointwise
maximum of the two separate transducer maps); mixing single- and dual-transducer summaries is
rejected ([`response_maps.py:55`](flow_controller/domain/response_maps.py#L55)):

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

</details>

### 4.13 Limits of the method

- **No proof of global optimality:** A **Converged** readout says only that the model sees no better
  region given the current tests.
- **Length-scale optimism:** A length scale hitting its upper cap (3.0) makes the model confident
  along that variable with little evidence (flagged as a warning).
- **Narrow valleys:** A sharp dip narrower than the spacing between tests can be missed.
- **Curse of dimensionality:** More searched variables need more tests; defaults scale with $d$
  ($2d$ initial points, $\max(1024,256d)$ pool, $n_{min}=\max(5d,n_{init})$, $10d$ dialog plan).
- **Finite candidate pool:** Exact points between Sobol + 128 local candidates are approached over
  successive tests rather than solved continuously.
- **Constant noise assumption:** One global white-noise variance $\sigma_w^2$ (plus supplied SEMs)
  cannot represent noise that jumps near an instability boundary.
- **O2 uncertainty excluded:** Corrected-NO SEM omits O2 uncertainty ([Section 4.5](#45-corrected-no)),
  so the model slightly overestimates precision near high O2.
- **Snapshot convergence checks:** Convergence uses diagnostics saved when each test was suggested,
  not refitted after later data.
- **Uneven map coverage:** Because tests cluster around low NO, post-hoc pressure maps remain
  uncertain in sparsely tested regions and do not establish stability boundaries.

## 5. Bayesian optimiser: running a campaign

Open the **Bayesian Optimiser** tab. The program suggests and records; it **never sends a flow
command** (the only guarded automatic transition is the operator-confirmed A → B step in the
response-time test of [Section 5.5](#55-no-response-time-test)). You always apply targets using the
normal controls, so MAX FLOW ceilings and ramps ([Section 2.3](#23-controls-and-safety)) remain in
force. Safe end points do not imply a safe transition between them.

### 5.1 Code map

Pure mathematics lives in `flow_controller/domain` (zero rig references, unable to actuate). Durable
records and validation live in `flow_controller/core/optimisation.py`; worker orchestration and
LabVIEW/MEXA wiring live in `flow_controller/core/optimiser_controller.py`; the interface lives in
`flow_controller/ui/qt_optimiser.py`.

<details>
<summary>Full module-to-section code map</summary>

| Calculation or job | File | Code | Section |
| --- | --- | --- | --- |
| Search configuration and limits | `domain/bayesian.py` | [`bayesian.py:70`](flow_controller/domain/bayesian.py#L70) | [4.2](#42-search-variables-and-limits) |
| Flow targets | `domain/rql.py` | [`rql.py:90`](flow_controller/domain/rql.py#L90) | [3.5](#35-flow-targets) |
| Bulk velocity | `domain/rql.py` | [`rql.py:56`](flow_controller/domain/rql.py#L56) | [4.3](#43-bulk-velocity-as-the-throughput-variable) |
| Measured operating point | `core/optimisation.py` | [`optimisation.py:1341`](flow_controller/core/optimisation.py#L1341) | [4.4](#44-measured-operating-point) |
| Corrected NO | `domain/bayesian.py` | [`bayesian.py:315`](flow_controller/domain/bayesian.py#L315) | [4.5](#45-corrected-no) |
| Initial design and suggestion | `domain/bayesian.py` | [`bayesian.py:476`](flow_controller/domain/bayesian.py#L476) | [4.6](#46-initial-space-filling-design) |
| Model fit | `domain/bayesian.py` | [`bayesian.py:362`](flow_controller/domain/bayesian.py#L362) | [4.7](#47-gaussian-process-model) |
| Noisy expected improvement | `domain/bayesian.py` | [`bayesian.py:470`](flow_controller/domain/bayesian.py#L470) | [4.8](#48-noisy-expected-improvement) |
| Convergence | `domain/convergence.py` | [`convergence.py:175`](flow_controller/domain/convergence.py#L175) | [4.9](#49-convergence-checks-and-campaign-plan) |
| Analyser response test | `domain/analyser_response.py` | [`analyser_response.py:238`](flow_controller/domain/analyser_response.py#L238) | [4.10](#410-no-response-time-and-window-timing) |
| TDMS search and matching | `domain/tdms_capture.py` | [`tdms_capture.py:422`](flow_controller/domain/tdms_capture.py#L422) | [4.10](#410-no-response-time-and-window-timing) |
| Pressure metrics | `domain/pressure.py` | [`pressure.py:401`](flow_controller/domain/pressure.py#L401) | [4.11](#411-pressure-responses) |
| Response maps | `domain/response_maps.py` | [`response_maps.py:79`](flow_controller/domain/response_maps.py#L79) | [4.12](#412-response-maps) |
| Campaign file | `core/optimisation.py` | [`optimisation.py:180`](flow_controller/core/optimisation.py#L180) | [5.2](#52-campaign-set-up-and-the-campaign-file) |
| Campaign folder and test folders | `core/campaign_export.py` | [`campaign_export.py:337`](flow_controller/core/campaign_export.py#L337) | [5.8](#58-records-and-csv-export) |
| Controller | `core/optimiser_controller.py` | [`optimiser_controller.py:178`](flow_controller/core/optimiser_controller.py#L178) | [5.4](#54-one-test-step-by-step) |
| Window (UI) | `ui/qt_optimiser.py` | [`qt_optimiser.py:1298`](flow_controller/ui/qt_optimiser.py#L1298) | [5.4](#54-one-test-step-by-step) |

</details>

### 5.2 Campaign set-up and the campaign file

**Before you begin:** Assign one NH3, one H2 and one Air controller in Stage 1, plus Stage-2 Air
(and Stage-2 fuels if fuel split is below 100 %). A pilot controller may stay assigned at zero or be
unassigned; every other assigned gas line must read zero during a measurement
([`optimiser_controller.py:623`](flow_controller/core/optimiser_controller.py#L623)).

Click **New experiment** ([`qt_optimiser.py:583`](flow_controller/ui/qt_optimiser.py#L583)). The
left column holds what is searched; the right column holds what stays fixed:

1. **Base bounds:** Lower and upper limits for H2 fraction, Stage-1 $\phi$ ($\ge 1$) and overall
   $\phi$ ($< 1$) ([Section 4.2](#42-search-variables-and-limits)).
2. **Throughput & fuel split:** Thermal input and Stage-1 fuel split start fixed; press **Search**
   beside either to turn it into a bounded search variable. **Search inlet bulk velocity** replaces
   thermal input with $U_1$ and locks the Stage-1 inlet area from the combustion card
   ([Section 4.3](#43-bulk-velocity-as-the-throughput-variable)).
3. **Design & pool size:** Initial space-filling count and Sobol pool size
   ([Section 4.6](#46-initial-space-filling-design)).
4. **O2 reference & window:** Reference O2 (default 15 %; **Use current O₂**
   [`qt_optimiser.py:882`](flow_controller/ui/qt_optimiser.py#L882) copies one fresh live MEXA
   reading) and minimum averaging duration $W$ (default 30 s, 5–3600 s).
5. **Plan & convergence:** Planned new tests (extendable later with **Extend plan**) and
   convergence criteria ([Section 4.9](#49-convergence-checks-and-campaign-plan)).

All settings are fixed once saved—changing bounds or O2 reference requires a new campaign file.
**Open** resumes a saved `.fcbo.json` campaign (including a pending test) without loading targets
or moving flows. Unfinished windows and unsaved typed text are not restored after closing. Fitting
uses scikit-learn and SciPy (run `install.bat` after upgrading).

<details>
<summary>Details: Campaign file schema, atomic persistence & limits</summary>

[`optimisation.py:191`](flow_controller/core/optimisation.py#L191) validates the plan, refuses an
existing file name and writes `<name>.fcbo.json` inside a dedicated campaign folder
([`qt_optimiser.py:2859`](flow_controller/ui/qt_optimiser.py#L2859); [Section 5.8](#58-records-and-csv-export)).
Initial design defaults are set by [`bayesian.py:118`](flow_controller/domain/bayesian.py#L118) and
[`bayesian.py:129`](flow_controller/domain/bayesian.py#L129). For a searched variable, the file
stores the midpoint of its bounds as a nominal placeholder that nothing reads.

| Key | Meaning |
| --- | --- |
| `schema` | Campaign schema number, 6 for new files ([`optimisation.py:33`](flow_controller/core/optimisation.py#L33)). |
| `id`, `created_at` | Campaign UUID and creation time. |
| `config` | Saved `SearchConfig`: variables, bounds, fixed values, reference O2, window length, pool size. |
| `trials` | One record per test, in order ([Section 5.8](#58-records-and-csv-export)). |
| `analyser_response` | Conditions A and B, retained response runs and selected run ([Section 5.5](#55-no-response-time-test)). |
| `plan` | Planned tests, minimum tests, improvement threshold, consecutive count and extension log. |
| `tdms_source` | TDMS folder, channels and calibrations, if set ([Section 5.3](#53-pressure-recording-set-up)). |
| `pressure_signature` | Comparison signature fixed by the first attached pressure result. |
| `objective`, `pilot` | Fixed text stating the NO basis and pilot-off requirement. |

The loader accepts schemas in [`optimisation.py:34`](flow_controller/core/optimisation.py#L34),
ignores keys from the removed mapping mode, treats a missing `plan` as open-ended with defaults,
and writes schema 6 on the next save (keep a backup if an older version must read it). Every save
goes through [`optimisation.py:163`](flow_controller/core/optimisation.py#L163)—written to a
temporary file, flushed to disk and atomically swapped at
[`optimisation.py:174`](flow_controller/core/optimisation.py#L174). Hard limits:
[`optimisation.py:40`](flow_controller/core/optimisation.py#L40) tests max,
[`optimisation.py:41`](flow_controller/core/optimisation.py#L41) bytes max on load.

</details>

### 5.3 Pressure recording set-up

Pressure is optional for every test and uses LabVIEW's existing `log` and `stop` UDP datagrams
([Section 2.6](#26-labview-udp-trigger))—no LabVIEW VI changes are needed. After each test the app
verifies that LabVIEW wrote a matching TDMS file, then reads the waveforms later on request
([Section 5.6](#56-maps-tab)). Reading TDMS requires `npTDMS` ([Section 1.2](#12-manual-installation)).

Click **TDMS source…** in the pending test once per campaign to select the recording folder, inspect
a sample file to pick **Pressure transducer 1** and **2**, and enter each transducer's calibration
scale/offset and calibration ID.

<details>
<summary>Details: TDMS source fields, calibration checks & edge cases</summary>

[`tdms_capture.py:47`](flow_controller/domain/tdms_capture.py#L47) validates the profile:

| Field | Rule | Code |
| --- | --- | --- |
| **Recording folder** | Existing absolute folder; only top-level `.tdms` files are searched (max 5,000). | [`tdms_capture.py:58`](flow_controller/domain/tdms_capture.py#L58), [`tdms_capture.py:216`](flow_controller/domain/tdms_capture.py#L216), [`tdms_capture.py:35`](flow_controller/domain/tdms_capture.py#L35) |
| **Pressure transducer 1 & 2** (**Inspect sample TDMS…**) | Two distinct time-domain waveforms (FFT/spectrum channels refused). Saved IDs stay `pressure_1` and `pressure_2`. | [`tdms_capture.py:135`](flow_controller/domain/tdms_capture.py#L135), [`tdms_capture.py:180`](flow_controller/domain/tdms_capture.py#L180), [`tdms_capture.py:113`](flow_controller/domain/tdms_capture.py#L113) |
| **Known units / scale / offset** | Scale $a$ and offset $b$ ([Section 4.11](#411-pressure-responses)), per transducer. Pa sets $a=1$, kPa sets $a=1000$. | [`tdms_capture.py:123`](flow_controller/domain/tdms_capture.py#L123) |
| **Calibration identifier** | Required for each transducer. | [`tdms_capture.py:122`](flow_controller/domain/tdms_capture.py#L122) |
| **Clipping limits** | Optional pair in stored units; any sample at or beyond a limit rejects the recording. | [`tdms_capture.py:125`](flow_controller/domain/tdms_capture.py#L125), [`tdms_capture.py:381`](flow_controller/domain/tdms_capture.py#L381) |
| **Minimum pressure recording (s)** | Default 1 s (max 3600 s), independent of NO window $W$. | [`tdms_capture.py:69`](flow_controller/domain/tdms_capture.py#L69) |
| **Spectrum band (Hz)** | Default 0 Hz to Nyquist. | [`tdms_capture.py:72`](flow_controller/domain/tdms_capture.py#L72), [`tdms_capture.py:384`](flow_controller/domain/tdms_capture.py#L384) |
| **Spectral segment / overlap** | Default 4096 / 2048 samples; overlap $<$ segment $\le$ record length. | [`tdms_capture.py:77`](flow_controller/domain/tdms_capture.py#L77), [`tdms_capture.py:79`](flow_controller/domain/tdms_capture.py#L79) |
| **Fallback sample rate (Hz)** | Used only when `wf_increment` is absent; must agree if both exist. | [`tdms_capture.py:248`](flow_controller/domain/tdms_capture.py#L248), [`tdms_capture.py:250`](flow_controller/domain/tdms_capture.py#L250) |
| **Use trigger time if no start timestamp** | Explicit fallback for one new file per trigger; duration must match interval within 2 s. File mtime is never used. | [`tdms_capture.py:259`](flow_controller/domain/tdms_capture.py#L259), [`tdms_capture.py:261`](flow_controller/domain/tdms_capture.py#L261) |

- New profiles record two transducers; campaigns with existing single-transducer results keep them.
- A group named `converted` does not prove units; `npTDMS` applies NI scaling stored in the file,
  so enter the conversion for the values `npTDMS` returns (avoid double-scaling).
- Both transducer slices must share rate, start, sample count and timing source
  ([`tdms_capture.py:369`](flow_controller/domain/tdms_capture.py#L369)). The first attached pressure
  result locks the campaign's `pressure_signature`.
- Recordings without a start timestamp can only be matched right after the test while new; if that
  check fails, pick the file manually before saving.
- On this rig, expected amplitudes are ~0.2 kPa (stable) and 3–6 kPa (unstable)—a sanity check after
  calibration, not a calibration factor or classification threshold.
- Pressure recordings may be much shorter than the NO window (e.g. 2 s pressure paired with a 30 s
  NO window, [Section 4.10](#410-no-response-time-and-window-timing)).
- Older `flow-pressure-v1` JSON messages remain supported
  ([`optimiser_controller.py:892`](flow_controller/core/optimiser_controller.py#L892)); sample
  payloads live in `docs/examples`.

</details>

### 5.4 One test, step by step

#### At-the-rig quick checklist

1. **Suggest:** Click **Suggest next test** (runs in the background; no flows move).
2. **Load targets:** Click **Load target fields** to fill the set-point boxes (pilot and unused
   lines set to 0). Review every value and apply flows using your normal controls.
3. **Settle & confirm:** Switch the pilot off, let the burner and flows settle, and tick **Flows
   settled**. Tick **Live MEXA capture** (requires receiver logging on) and/or **Burner photo** if
   desired.
4. **Capture the window:**
   - *With LabVIEW pressure:* Leave **LabVIEW trigger** ticked, click **Arm LabVIEW**, and start/stop
     recording in LabVIEW. **Keep the burner steady after `stop`** until the delayed NO tail
     finishes automatically.
   - *NO only:* Untick **LabVIEW trigger**, click **Start window**, wait at least $W$ seconds (plus
     any response delay $d$), then click **Finish window**.
5. **Save (or invalidate):** Review the NO/O2 means (or type manual dry averages), tick **Uncorrected
   dry averages from this saved window**, and click **Save result**. If the condition was unstable or
   unusable, click **Mark test invalid** with a brief reason instead.
6. **Repeat the loop:** Watch the plan line, **Model** slice and convergence readout. When finished
   (or anytime), open **Maps** and click **Read pressure recordings** to process TDMS waveforms.

#### Page layout and live Model tab

The **Bayesian Optimiser** tab ([`qt_optimiser.py:1298`](flow_controller/ui/qt_optimiser.py#L1298))
pairs a scrolling campaign **lane** on the left (oldest test at top, pending test in hand at bottom,
action bar underneath) with four live views on the right: **Model**, **History**, **Maps** and
**Response time**.

The **Model** tab draws a 1D slice of the NO GP ([Section 4.7](#47-gaussian-process-model)) along
any chosen variable from the 2nd completed test onward (fixing other variables at the suggested test,
or the lowest-NO test when none is pending). The **darker band** shows uncertainty in the true mean
($\pm 2\sigma$); the **paler band** adds fitted test-to-test noise to show where one more reading is
expected to land. Below it, **Lowest NO against tests** tracks progress over the campaign.

<details>
<summary>Details: Page parts, Model slice band equations & code</summary>

| Part | Contents | Code |
| --- | --- | --- |
| Top row | campaign file and fixed settings, **New experiment**, **Open…**, **Import earlier tests…**, **Import initial tests**, **Open folder** | |
| Lane | objective, plan & convergence line, then one entry per test (tick = completed, filled tick = lowest NO, dash = invalid); entries redraw only when changed | [`qt_optimiser.py:1804`](flow_controller/ui/qt_optimiser.py#L1804), [`qt_optimiser.py:1898`](flow_controller/ui/qt_optimiser.py#L1898) |
| Test in hand | measurement window, pressure record and result fields of the pending test | [`qt_optimiser.py:1629`](flow_controller/ui/qt_optimiser.py#L1629) |
| Bar under the lane | pending test controls, ticks, **Extend plan**, **Load target fields**, **Arm LabVIEW** / **Start window**, **Suggest next test** (next action highlighted in accent) | [`qt_optimiser.py:1732`](flow_controller/ui/qt_optimiser.py#L1732) |
| Beside the lane | while the analyser link gives readings, the live view: NO corrected to the campaign's reference O2 (15 % with no campaign open) as the headline and 5-minute trace, with raw dry NO and O2 beside it; below it, **Model**, **History**, **Maps**, **Response time**, **Tolerances** ([`qt_optimiser.py:2654`](flow_controller/ui/qt_optimiser.py#L2654)) | [`qt_optimiser.py:1978`](flow_controller/ui/qt_optimiser.py#L1978) |

Model slice fit (runs in background only while the tab is visible, [`qt_optimiser.py:2093`](flow_controller/ui/qt_optimiser.py#L2093), [`qt_optimiser.py:2124`](flow_controller/ui/qt_optimiser.py#L2124), [`response_maps.py:148`](flow_controller/domain/response_maps.py#L148); before `initial_points` completes, the search itself is still space-filling and does not use this fit):

```math
\begin{aligned}
m(x) &= \bar y+s_y\mu(u)
\\ \mathrm{darker\ band} &= m(x)\pm 2 s_y\sigma(u)
\\ \mathrm{paler\ band} &= m(x)\pm 2 s_y\sqrt{\sigma^2(u)+\sigma_w^2}
\end{aligned}
```

Code: bands [`qt_optimiser.py:2162`](flow_controller/ui/qt_optimiser.py#L2162), fitted noise [`response_maps.py:184`](flow_controller/domain/response_maps.py#L184), progress plot [`qt_optimiser.py:3274`](flow_controller/ui/qt_optimiser.py#L3274).

<!-- code: flow_controller/ui/qt_optimiser.py:2162-2166 -->
```python
self._band_low.setData(x, mean - BAND_SIGMAS * sd)
self._band_high.setData(x, mean + BAND_SIGMAS * sd)
spread = BAND_SIGMAS * np.sqrt(sd ** 2 + result["noise_sd"] ** 2)
self._wide_low.setData(x, mean - spread)
self._wide_high.setData(x, mean + spread)
```

</details>

<details>
<summary>Details: Full 12-step internal walkthrough & code links</summary>

1. **Suggest:** [`optimiser_controller.py:554`](flow_controller/core/optimiser_controller.py#L554) refuses if a test is pending or the plan is reached, then starts `SuggestionWorker` ([`optimiser_controller.py:70`](flow_controller/core/optimiser_controller.py#L70)) calling `suggest()`.
2. **Save pending test:** Ceilings are rechecked; [`optimisation.py:505`](flow_controller/core/optimisation.py#L505) saves status `pending`, a new `capture_id` and an empty window. Only one test can be pending.
3. **Load targets:** [`optimiser_controller.py:626`](flow_controller/core/optimiser_controller.py#L626) checks staged mode, idle sequence, unique role assignments ([`optimiser_controller.py:623`](flow_controller/core/optimiser_controller.py#L623)) and MAX FLOW ceilings ([`optimiser_controller.py:613`](flow_controller/core/optimiser_controller.py#L613)), then fills target fields without sending commands.
4. **Prepare measurement:** Switch pilot off, tick **Flows settled**, optionally enable **Live MEXA capture** (with receiver logging on) and **Burner photo** ([Section 2.5](#25-logging-and-graphs)).
5. **Start window:** With **LabVIEW trigger** ticked (default, [`qt_optimiser.py:2891`](flow_controller/ui/qt_optimiser.py#L2891)), **Arm LabVIEW** snapshots the TDMS folder and waits for `log` ([`optimiser_controller.py:800`](flow_controller/core/optimiser_controller.py#L800)). Unticking switches to **Start window** ([`optimiser_controller.py:1177`](flow_controller/core/optimiser_controller.py#L1177)). Both call [`optimiser_controller.py:642`](flow_controller/core/optimiser_controller.py#L642) to verify fresh telemetry ([`optimiser_controller.py:649`](flow_controller/core/optimiser_controller.py#L649)), and zero on all unused/pilot lines; a flow of the test that is outside its tolerance is named in the status line and recorded, not refused.
6. **Check each sample:** [`optimisation.py:1737`](flow_controller/core/optimisation.py#L1737) compares each flow and setpoint with the tracking tolerance of [Section 4.4](#44-measured-operating-point) (and `1e-6` setpoint tolerance for zero targets) and records a reading outside it with the window instead of discarding the window. A pass with a missing reading is skipped ([`optimiser_controller.py:1244`](flow_controller/core/optimiser_controller.py#L1244)). A telemetry gap, duration over 1 hour ([`optimiser_controller.py:1255`](flow_controller/core/optimiser_controller.py#L1255)) or rig config/state change ([`optimiser_controller.py:1403`](flow_controller/core/optimiser_controller.py#L1403)) discards the window.
7. **Finish window:** [`optimiser_controller.py:1272`](flow_controller/core/optimiser_controller.py#L1272) computes flow statistics, reconstructs the measured point and calls [`optimisation.py:1523`](flow_controller/core/optimisation.py#L1523). LabVIEW windows auto-finish once [`optimiser_controller.py:846`](flow_controller/core/optimiser_controller.py#L846) confirms `stop`, the NO tail deadline ([`optimiser_controller.py:835`](flow_controller/core/optimiser_controller.py#L835)) and full fresh flow/MEXA coverage.
8. **Check TDMS file:** [`optimiser_controller.py:1016`](flow_controller/core/optimiser_controller.py#L1016) launches [`tdms_capture.py:422`](flow_controller/domain/tdms_capture.py#L422), waiting for a new/changed file to stay quiet for 2 s (60 s timeout), rejecting incomplete segments ([`tdms_capture.py:186`](flow_controller/domain/tdms_capture.py#L186)) and checking metadata only ([`tdms_capture.py:490`](flow_controller/domain/tdms_capture.py#L490); clipping/NaN checks happen when read in [Section 5.6](#56-maps-tab)). Ambiguous/missing matches never guess the newest file; **Choose TDMS file…** lets you pick manually. Path is saved by [`optimisation.py:605`](flow_controller/core/optimisation.py#L605).
9. **Save result:** Manual windows call [`optimiser_controller.py:1471`](flow_controller/core/optimiser_controller.py#L1471); live MEXA windows lock the streamed means and call [`optimiser_controller.py:1483`](flow_controller/core/optimiser_controller.py#L1483). Both commit via [`optimisation.py:690`](flow_controller/core/optimisation.py#L690).
10. **Discard or invalidate:** **Discard window** clears the capture and keeps the test pending; **Mark test invalid** ([`optimiser_controller.py:1502`](flow_controller/core/optimiser_controller.py#L1502)) logs a written reason and excludes the point from the model. Neither zeroes the rig.
11. **Continue / repeat / extend:** Use **History** to repeat a completed test or export CSV, and **Extend plan** (or **Set plan**) when the budget is reached.
12. **Read pressure recordings:** Run on the **Maps** tab whenever convenient ([Section 5.6](#56-maps-tab)).

</details>

<details>
<summary>Details: Window & live MEXA data-acceptance rules</summary>

These are data-acceptance checks, not safety limits or proof of a stable flame:

| Rule | Value | Code |
| --- | --- | --- |
| Flow and set point against target, every pass; outside is recorded, not discarded | larger of 0.05 SLPM and 3 % by default, set for each meter on the **Tolerances** tab ([Section 4.4](#44-measured-operating-point)) | [`optimisation.py:1744`](flow_controller/core/optimisation.py#L1744) |
| Fresh flow passes in the window | at least 3 | [`optimisation.py:1772`](flow_controller/core/optimisation.py#L1772) |
| Window duration | $W$ to 3600 s | [`optimisation.py:1535`](flow_controller/core/optimisation.py#L1535) |
| New MEXA samples in a live window | at least 3, spanning $W$ | [`records.py:319`](mexa_bridge/records.py#L319) |
| Age of a MEXA reading | at most 5 s | [`records.py:20`](mexa_bridge/records.py#L20) |
| MEXA timestamp ahead of this PC's clock | at most 1 s | [`records.py:229`](mexa_bridge/records.py#L229) |
| Analyser acquisition cycle | at most 3 s | [`records.py:271`](mexa_bridge/records.py#L271) |
| Measured coordinates outside the campaign bounds | recorded and shown, not discarded | [`optimisation.py:1506`](flow_controller/core/optimisation.py#L1506) |
| Fixed thermal input further from its set value than the campaign's thermal input tolerance (3 % by default) | recorded and shown, not discarded | [`optimisation.py:1510`](flow_controller/core/optimisation.py#L1510) |

Any disconnect, source restart, missing sequence number, invalid reading, simulated source, unknown
basis or analyser mode change in the reader run discards a live capture
([MEXA setup](docs/MEXA_SETUP.md)). Each analyser record counts once regardless of flow polling rate; SDs are saved for provenance and not
converted into SEMs because consecutive readings may be correlated.

</details>

### 5.5 NO response-time test

Use the **Response time** tab ([`qt_optimiser.py:2543`](flow_controller/ui/qt_optimiser.py#L2543))
before running live MEXA measurements to measure the transport + settling delay $d$
([Section 4.10](#410-no-response-time-and-window-timing)):

1. Settle a live condition and click **Store live as A** ([`analyser_response_controller.py:183`](flow_controller/core/analyser_response_controller.py#L183)).
2. Settle a noticeably different NO condition and click **Store live as B** (storing A or B clears
   any earlier selected calibration).
3. Return the rig to A and let every flow settle.
4. Click **Start A → B response test** and confirm the displayed transition
   ([`analyser_response_controller.py:311`](flow_controller/core/analyser_response_controller.py#L311)).
5. Leave the rig alone: after a stable baseline ($\ge 15$ s), the controller commands B through the
   normal ramp/ceiling interlocks, confirms B flows settle, and detects the new NO plateau.

If a store or a start is refused, the reason is shown in amber on the Response time tab, under the
buttons. Start is checked before the confirmation appears
([`analyser_response_controller.py:261`](flow_controller/core/analyser_response_controller.py#L261)),
so the usual cause, the rig still sitting at B after storing it, is reported with the A flows to
return to. An unusable analyser reading is reported with its cause
([`records.py:243`](mexa_bridge/records.py#L243)): standby, warm-up, an alarm, or NO/O2 outside its
range. A run discarded part-way names the controller that moved and what it read.

A controller may overshoot when B is commanded. The measured flow of a line that B changes may leave
the A-to-B range for up to 30 s at a time without ending the test; the flows count as settled only
after it is back at B. A setpoint outside the range, or a line that B leaves alone moving out of
tolerance, still discards the run at once.

While the test runs, the same line says what it is still waiting for and the figures it is judged
on, for example a baseline drifting 6.2 ppm against a 4.0 ppm limit or a plateau that needs 80 s to
average out the NO fluctuation. A timeout repeats that reason. Normal fluctuation does not fail the
test: the plateau is averaged for longer, up to 300 s by default, and it is the average that must be steady. If
the line says NO is fluctuating too much for the step, choose A and B further apart in NO.

**Settling limits**, lower on the same tab, change when NO counts as settled at B:

| Setting | Default | Range | Effect |
| --- | --- | --- | --- |
| Allowed drift | 5 % of the NO change | 1 to 20 %, or 0.5 to 50 ppm | Trend allowed across the averaged plateau. Choose the unit beside the value. As a percentage, a drift of 1.5 ppm is always allowed; in ppm, the limit is exactly the value set. Too large a value ends the test before NO has settled and makes the delay too short. |
| Longest averaging time | 300 s | 20 to 600 s | Raise it when NO fluctuates strongly and A and B cannot be further apart. |
| Time it must stay settled | 10 s | 5 to 60 s | Extra time the plateau must keep passing before the test ends. |

The fluctuation itself is measured by the test, so there is nothing to set for it. **Reset to defaults**
restores all three. The limits are kept between sessions, cannot change while a test runs, apply from
the next test and are saved with each run (ranges [`analyser_response.py:89`](flow_controller/domain/analyser_response.py#L89), change [`analyser_response_controller.py:102`](flow_controller/core/analyser_response_controller.py#L102)).

A successful run is selected automatically for later live windows. Cancelling never sends a
return-to-A command or zeroes the rig—the operator remains responsible for the burner.

<details>
<summary>Details: Response-test interlocks, acceptance rules & storage</summary>

B is commanded via [`analyser_response_controller.py:333`](flow_controller/core/analyser_response_controller.py#L333)
and `FlowSession.set_role_setpoint`, so assignments, MAX FLOW ceilings, zero locks and ramps all
apply (a ramped move is therefore not an instantaneous step). Results are saved in
`analyser_response` ([`optimisation.py:437`](flow_controller/core/optimisation.py#L437); up to 20
runs retained) and selected via [`optimisation.py:481`](flow_controller/core/optimisation.py#L481)
and [`optimisation.py:485`](flow_controller/core/optimisation.py#L485), delaying live averaging in
[`optimiser_controller.py:1209`](flow_controller/core/optimiser_controller.py#L1209). Delay-phase
samples stay in receiver logs and `raw.csv` (`response delay` phase) without entering the mean.

| Rule | Value | Code |
| --- | --- | --- |
| NO range of an accepted sample | 0 to 5000 ppm | [`analyser_response.py:371`](flow_controller/domain/analyser_response.py#L371) |
| Same source ID throughout | non-empty, unchanged | [`analyser_response.py:381`](flow_controller/domain/analyser_response.py#L381) |
| Sequence numbers | advance by exactly 1 | [`analyser_response.py:383`](flow_controller/domain/analyser_response.py#L383) |
| Largest gap between samples | 5 s | [`analyser_response.py:56`](flow_controller/domain/analyser_response.py#L56) |
| Samples per run | 4000 | [`analyser_response.py:58`](flow_controller/domain/analyser_response.py#L58) |
| Minimum stable baseline | 15 s | [`analyser_response.py:34`](flow_controller/domain/analyser_response.py#L34) |
| Baseline search timeout | 120 s | [`analyser_response_controller.py:22`](flow_controller/core/analyser_response_controller.py#L22) |
| B flows held in tolerance before plateau | 3 s | [`analyser_response_controller.py:19`](flow_controller/core/analyser_response_controller.py#L19) |
| Response timeout after B is commanded | 900 s | [`analyser_response.py:57`](flow_controller/domain/analyser_response.py#L57) |

Every live sample must be valid, unsimulated, dry and uncorrected from the same receiver
log; any telemetry loss, tracking failure or rig configuration change discards the run
([`analyser_response_controller.py:526`](flow_controller/core/analyser_response_controller.py#L526)).

</details>

### 5.6 Maps tab

Once `initial_points` tests are complete, open **Maps** to inspect 2D slices of corrected NO (and
pressure, once enough tests have pressure attached):

1. Pick the horizontal and vertical variables (other variables hold at the selected completed test's
   measured values, or bound midpoints).
2. Choose the **Pressure response** (RMS or dominant spectral amplitude) and press **Refresh maps**
   (draws a 20 × 20 slice; infeasible cells are blank).
3. Tick **Show uncertainty (latent SD)** to switch between predicted means and model uncertainty.

A two-transducer campaign plots each transducer plus the larger reading; a bulk-velocity campaign
adds a deterministic thermal-input plot (kW). Changing the slice, ceilings or pressure metric clears
the drawn maps.

Click **Read pressure recordings** (the button shows the backlog count) at any time—usually at the
end of a campaign—to process waiting TDMS files in the background without moving any flows.

<details>
<summary>Details: Map worker & deferred TDMS reading pipeline</summary>

- **Refresh maps** enable check: [`qt_optimiser.py:2493`](flow_controller/ui/qt_optimiser.py#L2493);
  background `MappingWorker`: [`qt_optimiser.py:2332`](flow_controller/ui/qt_optimiser.py#L2332),
  [`qt_optimiser.py:478`](flow_controller/ui/qt_optimiser.py#L478) calling `predict_maps`
  ([Section 4.12](#412-response-maps)).
- **Read pressure recordings** processes every own completed test with a LabVIEW interval, TDMS
  source and no pressure summary yet
  ([`optimiser_controller.py:1066`](flow_controller/core/optimiser_controller.py#L1066), one test at a
  time in [`optimiser_controller.py:132`](flow_controller/core/optimiser_controller.py#L132); read
  imported tests in their own campaign before importing):
  1. **Find the file:** Uses the path saved by the post-test check, or falls back to
     [`tdms_capture.py:602`](flow_controller/domain/tdms_capture.py#L602) matching waveform times to
     `log`–`stop` (recordings without a start timestamp are never auto-matched here,
     [`tdms_capture.py:609`](flow_controller/domain/tdms_capture.py#L609)).
  2. **Read & compute:** `process_tdms_capture` ([`tdms_capture.py:288`](flow_controller/domain/tdms_capture.py#L288))
     crops to the interval and [`pressure.py:401`](flow_controller/domain/pressure.py#L401) computes
     the metrics without altering the TDMS file.
  3. **Validate & attach:** [`optimisation.py:663`](flow_controller/core/optimisation.py#L663) calls
     [`optimisation.py:623`](flow_controller/core/optimisation.py#L623) checking IDs, 2 s interval
     tolerance ([`optimisation.py:652`](flow_controller/core/optimisation.py#L652)), minimum duration
     and campaign `pressure_signature` (refusing conflicting overwrites at
     [`optimisation.py:678`](flow_controller/core/optimisation.py#L678)), and adds the summary to
     `condition_log` ([`optimisation.py:685`](flow_controller/core/optimisation.py#L685)).
- Unread tests stay in the backlog with reasons listed in the status line; if recordings moved,
  update **TDMS source…** and retry.

</details>

### 5.7 Importing earlier tests

You can warm-start a new campaign with completed tests from earlier runs—either directly from
`.fcbo.json` files (**Import earlier tests…**) or by copying test folders into the campaign's
`initial tests` folder and clicking **Import initial tests**.

- **What imports do:** Imported tests count as completed tests for the initial design, GP model and
  minimum-tests check, **without counting against your `planned_tests` budget**
  ([`optimisation.py:338`](flow_controller/core/optimisation.py#L338)). If they cover `initial_points`,
  the very first suggestion comes from the GP model.
- **Day-to-day drift caveat:** The model has no term for day-to-day rig drift. Only import tests
  from the same rig, calibration and transducer positions, and repeat 1–2 imported conditions early
  to confirm reproducibility.

<details>
<summary>Details: Import rules, recomputed fields & skip conditions</summary>

**Import earlier tests…** ([`qt_optimiser.py:2874`](flow_controller/ui/qt_optimiser.py#L2874)) calls
[`optimiser_controller.py:495`](flow_controller/core/optimiser_controller.py#L495) and
[`optimisation.py:715`](flow_controller/core/optimisation.py#L715). **Import initial tests**
([`optimiser_controller.py:512`](flow_controller/core/optimiser_controller.py#L512)) scans
`initial tests` via [`campaign_export.py:266`](flow_controller/core/campaign_export.py#L266) and
[`optimisation.py:741`](flow_controller/core/optimisation.py#L741), copying and renumbering each
imported test's `raw.csv` and `flow_log.csv`. Refused while a test is pending or on self-import.

- **Copied unchanged:** flow window & statistics, raw NO/O2/SEM, compatible pressure summary
  (dropped if incompatible, never skips the test), and burner photo record.
- **Recomputed:** operating point in this campaign's variables
  ([`optimisation.py:709`](flow_controller/core/optimisation.py#L709)), corrected NO at this
  campaign's reference O2 ([`optimisation.py:799`](flow_controller/core/optimisation.py#L799)),
  condition log and method ([`optimisation.py:105`](flow_controller/core/optimisation.py#L105)).

| Skip condition | Tolerance / Rule |
| --- | --- |
| Measured coordinate outside bounds | bounds + `1e-10` slack |
| Fixed thermal input differs from measured | this campaign's thermal input tolerance, 3 % by default |
| Fixed stage-1 split differs from measured | 3 % ([`optimisation.py:1515`](flow_controller/core/optimisation.py#L1515)) |
| Saved window shorter than minimum $W$ | checked by `validate_window` |
| Same original test already present | original `(experiment_id, trial_id)` ([`optimisation.py:788`](flow_controller/core/optimisation.py#L788)) |
| Campaign full | 500 tests |

Pending/invalid source tests are ignored. Chain imports preserve original identity so duplicates are
blocked; repeats imported together keep their replicate grouping. Tampered records fail on load at
[`optimisation.py:237`](flow_controller/core/optimisation.py#L237) and
[`optimisation.py:1140`](flow_controller/core/optimisation.py#L1140).

</details>

### 5.8 Records and CSV export

Every campaign lives in its own folder, with the authoritative `.fcbo.json` file, a campaign-wide
`processed.csv`, an `initial tests` drop-in folder, and one folder per test holding its individual
samples:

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
| `raw.csv` | Every analyser record of the window (MEXA receiver columns, [`records.py:25`](mexa_bridge/records.py#L25)); manual entry adds one `entered average` row | Window saved (typed row on result save) |
| `flow_log.csv` | Every flow-controller pass ([Section 2.5](#25-logging-and-graphs) columns without `mexa_`, plus `timestamp_utc`) | Window saved |
| `processed.csv` | One summary row for this test (or all tests in the campaign root) | After every change to a test |
| `test.json` | Self-contained test + campaign metadata for [Section 5.7](#57-importing-earlier-tests) | After every change to the test |

Each row in `raw.csv` and `flow_log.csv` carries `test`, `trial_id` and `phase` (`response delay`
vs. `window`). Discarded windows write nothing. Use **Open folder** to jump straight to the
campaign folder.

<details>
<summary>Details: Trial JSON keys, load integrity checks & CSV column groups</summary>

#### Trial keys inside `.fcbo.json`

| Group | Keys |
| --- | --- |
| Identity | `id`, `number`, `status` (`pending`, `completed` or `invalid`), `method`, `created_at`, `repeat_of`, `capture_id` |
| Suggestion | `point`, predicted NO, latent SD, expected improvement, seed, pool counts, flow ceilings, training SHA-256, fitted kernel/noise/normalisation |
| Window | `window` (times, target flows, mean setpoints & flows with per-role stats, observed point, assignments, start/end rig context, `mexa` stats, `labview_capture`, pre-window delay) |
| Result | `result` (raw NO & O2, optional SEM, corrected NO & SEM, notes, `source`: `manual` or `mexa_stream`) |
| Pressure | `pressure` (validated summary, calibration, settings, file hash, timing association) and `pressure_recording` ([`optimisation.py:1070`](flow_controller/core/optimisation.py#L1070)) |
| Photo | `photo` (`path`, `capture_id`, `requested_at`, `saved_at`, [`optimisation.py:1054`](flow_controller/core/optimisation.py#L1054)) |
| Provenance | `condition_log` (schema 1, [`optimisation.py:1089`](flow_controller/core/optimisation.py#L1089)), `imported_from` |

On load, [`optimisation.py:273`](flow_controller/core/optimisation.py#L273) rechecks contiguous
numbering, unique IDs, at most one pending test, window validity, corrected NO agreement to `1e-7`
([`optimisation.py:259`](flow_controller/core/optimisation.py#L259)), pressure/recording/photo
schemas and `condition_log` consistency ([`optimisation.py:1160`](flow_controller/core/optimisation.py#L1160)).
Damaged files are refused rather than silently repaired. Passes are recorded by
[`optimiser_controller.py:1237`](flow_controller/core/optimiser_controller.py#L1237) and written
before saving at [`optimiser_controller.py:1310`](flow_controller/core/optimiser_controller.py#L1310);
after every commit, [`optimisation.py:403`](flow_controller/core/optimisation.py#L403) refreshes
changed test folders atomically via [`campaign_export.py:337`](flow_controller/core/campaign_export.py#L337)
(if Excel holds a CSV locked, the campaign JSON still saves and the next save retries).

#### CSV export column groups

On-demand export ([`optimisation.py:947`](flow_controller/core/optimisation.py#L947)) refuses to
overwrite `.fcbo.json` and prefixes text starting with `=`, `+`, `-` or `@` with an apostrophe
([`optimisation.py:961`](flow_controller/core/optimisation.py#L961)) to prevent spreadsheet formula
injection:

| Group | Contents |
| --- | --- |
| Test | number, status, requested variables, power, split, reference O2, notes |
| Result | raw dry NO and O2, corrected NO and SEM, observed variables |
| Window | start, end, delay, response run, total observation, flow statistics JSON |
| MEXA | source ID, sequence range, sample count, channel SDs, audit-log path, channel statistics JSON |
| Suggestion & model | method, seed, pool counts, training hash, kernel, length scales, noise, Monte Carlo draws |
| Pressure | capture ID, RMS, dominant amplitude & frequency per transducer, raw file, found recording file, summary JSON |
| Import | `imported_from_file`, `imported_from_test`, `imported_from_experiment_id`, `imported_from_trial_id` |
| Photo | `photo_file`, `photo_requested_at`, `photo_saved_at` |
| Log | full compact `condition_log_json` cell |

</details>

## 6. Files, development and troubleshooting

### 6.1 Configuration and data files

| Data | Default location | Override | Code |
| --- | --- | --- | --- |
| Acquisition logs | `Documents\Flow Controller` | choose a path in the UI | [`session.py:126`](flow_controller/core/session.py#L126) |
| Saved sequences | `Documents\Flow Controller\sequences` | choose a path when saving | [`session.py:121`](flow_controller/core/session.py#L121) |
| Optimiser campaigns | a folder named after the campaign, holding the `.fcbo.json` file and one folder per test | none | [Section 5.8](#58-records-and-csv-export) |
| Full scale, MAX FLOW and ramp settings per unit | `unit_prefs.json` beside the project | `FLOW_CONTROLLER_UNIT_PREFS` | [`unit_prefs.py:34`](flow_controller/core/unit_prefs.py#L34) |
| Combustion inlet and refresh settings | `combustion_prefs.json` beside the project | `FLOW_CONTROLLER_COMBUSTION_PREFS` | [`combustion_prefs.py:31`](flow_controller/core/combustion_prefs.py#L31) |
| UI theme | `ui_theme.json` beside the project | `FLOW_CONTROLLER_UI_CONFIG` | [`qt_config.py:242`](flow_controller/ui/qt_config.py#L242) |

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
& "$env:USERPROFILE\.flow-controller-v4\venv\Scripts\python.exe" -m pip install pytest
& "$env:USERPROFILE\.flow-controller-v4\venv\Scripts\python.exe" -m pytest tests -q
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

Three scripts look after this manual and the code. The test suite also runs the dead-code check,
through `tests/test_dead_code.py`, so run the tests before you commit:

| Script | Job |
| --- | --- |
| `scripts/check_manual_links.py` | fails when a code link, a section link, a code box or an equation form no longer holds; `--refresh` rewrites the boxes from their markers after the source moves |
| `scripts/check_dead_code.py` | fails when a function, class, method or file has no user outside the tests |
| `scripts/make_manual_figures.py` | redraws the SVG figures of Section 4 from the application's own model functions |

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
| A flow shows `--` | The controller has missed two passes in a row, or monitoring is stopped. Check its power, cable and address, and read the system log. The gas may still be flowing. |
| **Transparent tint** is greyed out in the appearance menu | Switch **Transparency effects** on under Windows Settings > Personalisation > Colours. Battery saver switches it off ([Section 2.2](#22-interface)). |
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

<a id="ref-r6"></a>**R6.** D. R. Jones, M. Schonlau and W. J. Welch,
“Efficient Global Optimization of Expensive Black-Box Functions,” *Journal of
Global Optimization*, 13, 455–492, 1998.
[doi:10.1023/A:1008306431147](https://doi.org/10.1023/A:1008306431147).

<a id="ref-r7"></a>**R7.** J. Snoek, H. Larochelle and R. P. Adams,
“Practical Bayesian Optimization of Machine Learning Algorithms,” *Advances in
Neural Information Processing Systems 25*, 2012.
[Official paper](https://proceedings.neurips.cc/paper/2012/hash/05311655a15b75fab86956663e1819cd-Abstract.html).

<a id="ref-r8"></a>**R8.** B. Letham, B. Karrer, G. Ottoni and E. Bakshy,
“Constrained Bayesian Optimization with Noisy Experiments,” *Bayesian
Analysis*, 14(2), 495–519, 2019.
[doi:10.1214/18-BA1110](https://doi.org/10.1214/18-BA1110).

<a id="ref-r9"></a>**R9.** C. K. I. Williams and C. E. Rasmussen,
“Gaussian Processes for Regression,” *Advances in Neural Information Processing
Systems 8*, 514–520, 1996.
[Official paper](https://proceedings.neurips.cc/paper_files/paper/1995/hash/7cce53cf90577442771720a370c3c723-Abstract.html).

<a id="ref-r10"></a>**R10.** M. S. Handcock and M. L. Stein, “A Bayesian
Analysis of Kriging,” *Technometrics*, 35(4), 403–410, 1993.
[doi:10.1080/00401706.1993.10485354](https://doi.org/10.1080/00401706.1993.10485354).

<a id="ref-r11"></a>**R11.** ISO 8178-1:2020, *Reciprocating internal
combustion engines — Exhaust emission measurement — Part 1: Test-bed
measurement systems of gaseous and particulate emissions*, fourth edition,
2020. [Official standard record](https://www.iso.org/standard/79330.html).
