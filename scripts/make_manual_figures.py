"""Draw the figures used by docs/BAYESIAN_OPTIMISER_MANUAL.md.

The model figures call the application's own functions (fit_gp,
noisy_expected_improvement), so they show what the code computes rather than
a sketch of it. Rerun after changing those functions:

    python scripts/make_manual_figures.py

Needs matplotlib, which the application itself does not use.
"""

from __future__ import annotations

import math
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from scipy.stats import qmc  # noqa: E402

from flow_controller.domain.bayesian import (  # noqa: E402
    fit_gp, latent_prediction, noisy_expected_improvement)

OUT = ROOT / "docs" / "figures"
BLUE, ORANGE, AQUA = "#257de0", "#f47230", "#00b894"
BAND, INK, MUTED, GRID, AXIS = "#cce3fd", "#191919", "#666666", "#e7e7e7", "#c2c2c2"

plt.rcParams.update({
    "svg.fonttype": "none", "font.family": "sans-serif", "font.size": 10,
    "axes.edgecolor": AXIS, "axes.labelcolor": MUTED, "axes.titlesize": 10.5,
    "axes.titleweight": "bold", "axes.titlecolor": INK, "axes.titlelocation": "left",
    "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True,
    "grid.color": GRID, "grid.linewidth": .8, "xtick.color": MUTED, "ytick.color": MUTED,
    "text.color": INK, "figure.facecolor": "white", "savefig.facecolor": "white",
    "lines.linewidth": 2, "legend.frameon": False,
})


def save(figure, name):
    OUT.mkdir(parents=True, exist_ok=True)
    figure.savefig(OUT / f"{name}.svg", bbox_inches="tight", metadata={"Date": None})
    plt.close(figure)


def window_timing():
    """Where the flow, pressure and NO intervals sit for the two ways of starting a window."""
    delay, window, record = 20, 30, 40
    figure, axes = plt.subplots(2, 1, figsize=(7.6, 4.6), sharex=True)
    lanes = ("NO average", "Flow average", "Pressure (TDMS)")

    def draw(axis, title, bars, events):
        axis.set_title(title)
        for lane, start, end, colour, label in bars:
            axis.barh(lane, end - start, left=start, height=.5, color=colour)
            axis.text((start + end) / 2, lane, label, ha="center", va="center",
                      color="white", fontsize=9)
        for time, label in events:
            axis.axvline(time, color=MUTED, linewidth=1, linestyle=(0, (3, 3)))
            axis.text(time, len(lanes) - .42, label, ha="center", va="bottom",
                      color=MUTED, fontsize=9)
        axis.set_yticks(range(len(lanes)), lanes)
        axis.set_ylim(-1.05, len(lanes) - .1)
        axis.grid(False)
        axis.tick_params(axis="y", length=0)

    draw(axes[0], "(a) Started with the Start window button",
         [(0, delay, delay + window, BLUE, "window W"),
          (1, delay, delay + window, AQUA, "window W")],
         [(0, "Start window"), (delay, "after delay d"), (delay + window, "Finish window")])
    axes[0].annotate("", (delay, -.6), (0, -.6),
                     arrowprops={"arrowstyle": "<->", "color": MUTED, "linewidth": 1})
    axes[0].text(delay / 2, -.68, "response delay d", ha="center", va="top", color=MUTED,
                 fontsize=9)

    end = max(record + delay, delay + window)
    draw(axes[1], "(b) Started by the LabVIEW log and stop triggers",
         [(0, delay, end, BLUE, "from log + d"),
          (1, 0, end, AQUA, "from log to the end of the NO tail"),
          (2, 0, record, ORANGE, "log to stop")],
         [(0, "log"), (record, "stop"), (end, "window saved")])
    for start, stop, label in ((0, delay, "response delay d"), (record, end, "NO tail, at least d")):
        axes[1].annotate("", (stop, -.6), (start, -.6),
                         arrowprops={"arrowstyle": "<->", "color": MUTED, "linewidth": 1})
        axes[1].text((start + stop) / 2, -.68, label, ha="center", va="top", color=MUTED,
                     fontsize=9)
    axes[1].set_xlabel("Time since the window was started (s). Example: d = 20 s, W = 30 s")
    figure.tight_layout()
    save(figure, "window-timing")


def initial_design():
    """Sobol pool in two variables and the first six maximin picks (the rule in suggest)."""
    pool = qmc.Sobol(2, scramble=True, seed=0).random_base2(8)
    picks = [int(np.argmin(np.linalg.norm(pool - .5, axis=1)))]
    while len(picks) < 6:
        distance = np.linalg.norm(pool[:, None, :] - pool[picks][None, :, :], axis=2).min(axis=1)
        picks.append(int(np.argmax(distance)))
    figure, axis = plt.subplots(figsize=(4.6, 4.4))
    axis.scatter(pool[:, 0], pool[:, 1], s=9, color=AXIS, label="Sobol candidate pool (256 points)")
    axis.scatter(pool[picks, 0], pool[picks, 1], s=90, color=BLUE, edgecolor="white",
                 linewidth=2, label="Initial tests, in the order chosen", zorder=3)
    for order, index in enumerate(picks, 1):
        axis.annotate(str(order), pool[index], xytext=(7, 7), textcoords="offset points",
                      fontweight="bold")
    axis.set(xlim=(-.03, 1.03), ylim=(-.03, 1.03), aspect="equal",
             xlabel="Variable 1 (normalised)", ylabel="Variable 2 (normalised)")
    axis.legend(loc="upper center", bbox_to_anchor=(.5, -.16), ncol=1)
    save(figure, "initial-design")


def matern_length_scale():
    """Matérn-5/2 correlation against distance for three length scales."""
    distance = np.linspace(0, 1, 300)
    figure, axis = plt.subplots(figsize=(6.2, 3.3))
    for scale, colour in ((.1, BLUE), (.3, ORANGE), (1.0, AQUA)):
        ratio = math.sqrt(5) * distance / scale
        correlation = (1 + ratio + ratio ** 2 / 3) * np.exp(-ratio)
        axis.plot(distance, correlation, color=colour, label=f"length scale ℓ = {scale:g}")
    axis.set(xlim=(0, 1), ylim=(0, 1.02),
             xlabel="Distance between two operating points in one normalised variable",
             ylabel="Correlation of their NO")
    axis.legend(loc="upper right", bbox_to_anchor=(1, 1))
    save(figure, "matern-length-scale")


def gp_and_ei():
    """One-variable example fitted and scored by the application's own functions."""
    def truth(x):
        return 95 - 38 * np.exp(-((x - .72) / .13) ** 2) - 16 * np.exp(-((x - .22) / .10) ** 2)

    rng = np.random.default_rng(3)
    tested = np.array([.05, .2, .36, .5, .62, .93])
    measured = truth(tested) + rng.normal(0, 1.5, len(tested))
    scale = max(float(measured.std()), 1.0)
    x = tested[:, None]
    gp, centre = fit_gp(x, measured, np.zeros(len(tested)), scale, seed=0)
    grid = np.linspace(0, 1, 401)[:, None]
    mean, variance = latent_prediction(gp, grid)
    mean, sd = mean * scale + centre, np.sqrt(variance) * scale
    score = noisy_expected_improvement(gp, np.unique(x, axis=0), grid,
                                       np.random.default_rng(0))[0] * scale
    chosen = float(grid[int(np.argmax(score)), 0])

    figure, (top, bottom) = plt.subplots(2, 1, figsize=(7.4, 5.2), sharex=True,
                                         gridspec_kw={"height_ratios": (2.2, 1)})
    top.fill_between(grid[:, 0], mean - 2 * sd, mean + 2 * sd, color=BAND,
                     label="Model mean ± 2 standard deviations")
    top.plot(grid[:, 0], mean, color=BLUE, label="Model mean")
    top.plot(grid[:, 0], truth(grid[:, 0]), color=MUTED, linewidth=1.2, linestyle=(0, (4, 3)),
             label="True surface (unknown to the model)")
    top.scatter(tested, measured, s=64, color=INK, edgecolor="white", linewidth=2, zorder=3,
                label="Completed tests")
    top.set(ylabel="Corrected NO (ppm)", title="Model after six tests")
    top.legend(loc="upper center", bbox_to_anchor=(.5, -.08), ncol=2)
    bottom.fill_between(grid[:, 0], 0, score, color=ORANGE, alpha=.25)
    bottom.plot(grid[:, 0], score, color=ORANGE)
    bottom.set(ylabel="Expected\nimprovement (ppm)", xlim=(0, 1), ylim=(0, None),
               xlabel="One search variable (normalised)", title="Score of every candidate")
    for axis in (top, bottom):
        axis.axvline(chosen, color=INK, linewidth=1, linestyle=(0, (3, 3)))
    bottom.annotate("next test", (chosen, float(score.max())), xytext=(34, 2),
                    textcoords="offset points", ha="left", va="center",
                    arrowprops={"arrowstyle": "-", "color": MUTED, "linewidth": 1})
    figure.tight_layout()
    save(figure, "gp-and-ei")


if __name__ == "__main__":
    for draw in (window_timing, initial_design, matern_length_scale, gp_and_ei):
        draw()
        print("wrote", draw.__name__)
