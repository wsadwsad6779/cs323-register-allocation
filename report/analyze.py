"""Audit the archived experiment and regenerate the paper's figures and numbers."""

import csv
import hashlib
import json
import re
from collections import defaultdict
from io import BytesIO
from pathlib import Path
from statistics import median

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib import font_manager
from matplotlib.colors import LinearSegmentedColormap, Normalize
from matplotlib.lines import Line2D
from matplotlib.ticker import NullLocator, PercentFormatter, StrMethodFormatter

HERE = Path(__file__).resolve().parent
RUN_ID = "full_20261123T175725"
DATA = HERE.parent / "cs323-register-allocation" / "data" / "exports" / "runs" / RUN_ID
FIGURES = HERE / "figures"
FAMILIES = ("arithmetic", "branch")
LEVELS = ("low", "medium", "high")
ALLOCATORS = ("greedy", "fast", "basic", "pbqp")
CASES = [(family, level) for family in FAMILIES for level in LEVELS]
PALETTE = dict(zip(ALLOCATORS, ("#175F67", "#AD4E2D", "#694F82", "#435F88")))
MARKERS = dict(zip(ALLOCATORS, ("o", "s", "^", "D")))
ALLOCATOR_LABELS = dict(zip(ALLOCATORS, ("Greedy", "Fast", "Basic", "PBQP")))
INK = "#192D34"
MUTED = "#4D6169"
GRID = "#DCE5E6"
PANEL = "#F0F3F4"

FONT_DIR = HERE / "assets" / "source-sans"
FONT_FILES = [FONT_DIR / f"SourceSans3-{weight}.ttf" for weight in ("Regular", "Semibold", "Bold")]
for font_path in FONT_FILES:
    font_manager.fontManager.addfont(font_path)
FIGURE_FONT = font_manager.FontProperties(fname=FONT_FILES[0]).get_name()
TITLE_SIZE = 12.8
LABEL_SIZE = 10.2


plt.rcParams.update({
    "font.family": FIGURE_FONT, "font.size": 10.8, "axes.labelsize": LABEL_SIZE,
    "axes.titlesize": TITLE_SIZE, "axes.titleweight": "semibold", "legend.fontsize": LABEL_SIZE,
    "text.color": INK, "axes.labelcolor": INK, "axes.edgecolor": GRID,
    "axes.spines.top": False, "axes.spines.right": False, "axes.spines.left": False,
    "xtick.color": MUTED, "ytick.color": MUTED, "xtick.major.size": 0,
    "ytick.major.size": 0, "xtick.labelsize": 10, "ytick.labelsize": 10,
    "pdf.fonttype": 42, "figure.facecolor": "white", "savefig.facecolor": "white",
})


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_csv(name):
    with (DATA / f"{name}.csv").open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def load_run():
    manifest = read_csv("manifest")
    builds = read_csv("compile_results")
    trials = read_csv("runtime_results")
    case_ids = {row["case_id"] for row in manifest}
    sorted_cases = defaultdict(list)
    for row in manifest:
        require(row["pressure_verified"] == "True", f"Unverified pressure: {row['case_id']}")
        sorted_cases[row["family"], row["level"]].append(row)
    require(len(manifest) == len(case_ids) == 120, "Expected 120 unique cases")
    require(set(sorted_cases) == set(CASES), "Unexpected workload or pressure level")
    for key in CASES:
        sorted_cases[key].sort(key=lambda row: int(row["seed"]))
        require([int(row["seed"]) for row in sorted_cases[key]] == list(range(1, 21)),
                f"Unexpected seed matrix for {key}")
    ir_by_case = {row["case_id"]: row["ir_sha256"] for row in manifest}
    expected = {(case, allocator) for case in case_ids for allocator in ALLOCATORS}
    by_build = {}
    for row in builds:
        key = (row["case_id"], row["allocator"])
        require(key not in by_build and key in expected, f"Unexpected build: {key}")
        require(row["run_id"] == RUN_ID and row["status"] == "ok"
                and row["ir_sha256"] == ir_by_case[key[0]], f"Invalid build: {key}")
        samples = json.loads(row["ra_pass_ms_samples"])
        require(len(samples) == 5 and all(np.isfinite(t) and t >= 0 for t in samples),
                f"Unexpected pass-time samples: {key}")
        pass_median = median(samples)
        require(pass_median == float(row["ra_pass_ms"]), f"Exported pass median differs: {key}")
        row["ra_pass_median_ms"] = pass_median
        by_build[key] = row
    require(set(by_build) == expected, "Incomplete build matrix")
    by_trial = defaultdict(dict)
    references = defaultdict(set)
    for row in trials:
        key = (row["case_id"], row["allocator"])
        trial = int(row["trial"])
        require(key in expected and trial not in by_trial[key], f"Unexpected trial: {key}, {trial}")
        require(row["run_id"] == RUN_ID and row["status"] == "ok"
                and row["valid"] == "True" and row["checksum_matches_reference"] == "True"
                and row["checksum"] and row["checksum"] == row["reference_checksum"]
                and int(row["input_size"]) == 4096, f"Invalid trial: {key}, {trial}")
        elapsed = float(row["ns_per_call"])
        require(np.isfinite(elapsed) and elapsed > 0, f"Invalid time: {key}, {trial}")
        by_trial[key][trial] = elapsed
        references[key[0]].add(row["reference_checksum"])
    require(set(by_trial) == expected and all(set(v) == set(range(10)) for v in by_trial.values()),
            "Incomplete trial matrix")
    require(all(len(values) == 1 for values in references.values()), "Inconsistent case references")
    return sorted_cases, by_build, by_trial


def summarize(cases, builds, timings, trials):
    runtime = {}
    for key in CASES:
        ids = [row["case_id"] for row in cases[key]]
        greedy = np.array([timings[i, "greedy"] for i in ids])
        fast = np.array([timings[i, "fast"] for i in ids])
        runtime[key] = (fast / greedy, (fast - greedy) / 1000)

    rng = np.random.default_rng(323)
    output = {"run_id": RUN_ID, "sha256": {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(DATA.glob("*.csv"))
    }, "allocation_time": {
        "samples_field": "ra_pass_ms_samples",
        "exported_median_field": "ra_pass_ms",
        "readings_per_build": 5,
        "per_build_statistic": "median",
        "reported_resolution_ms": 0.1,
    }, "bootstrap_resamples": 10000, "bootstrap_seed": 323, "groups": {}}
    for key in CASES:
        ids = [row["case_id"] for row in cases[key]]
        ratio, delta = runtime[key]
        indices = rng.integers(0, len(ids), (10000, len(ids)))
        pressure = [int(row["measured_pressure"]) for row in cases[key]]

        def interval(values):
            return np.percentile(np.median(values[indices], axis=1), [2.5, 97.5]).tolist()

        group = {
            "pressure_range": [min(pressure), max(pressure)],
            "pressure_median": median(pressure),
            "ratio_median": float(np.median(ratio)), "ratio_ci": interval(ratio),
            "difference_us_median": float(np.median(delta)), "difference_us_ci": interval(delta),
            "allocators": {},
        }
        for allocator in ALLOCATORS:
            series = [builds[i, allocator] for i in ids]
            native = [row for row in series if row["spill_count_verified"] == "True"]
            mir = [row for row in series if row["mir_spill_verified"] == "True"]
            native_fields = ("fast_num_stores", "fast_num_loads") if allocator == "fast" else (
                f"{allocator}_num_spills", f"{allocator}_num_reloads")
            stats = {
                "native_verified": len(native), "mir_verified": len(mir),
                "ra_median_below_resolution": sum(row["ra_pass_median_ms"] == 0 for row in series),
                "ratio_to_greedy_median": median(timings[i, allocator] / timings[i, "greedy"] for i in ids),
            }
            for name, rows in (
                ("ra_pass_median_ms", series), ("text_section_bytes", series), ("frame_size_bytes", series),
                ("mir_spill_stores", mir), ("mir_spill_loads", mir),
                *((field, native) for field in native_fields),
            ):
                values = [float(row[name]) for row in rows if row[name] not in ("", None)]
                stats[name] = median(values) if values else None
            group["allocators"][allocator] = stats
        output["groups"]["/".join(key)] = group

    output["illustrative_cases"] = {}
    for family in FAMILIES:
        low = (family, "low")
        ratio = runtime[low][0]
        center = output["groups"][f"{family}/low"]["ratio_median"]
        candidates = [(abs(value - center), row) for row, value in zip(cases[low], ratio)
                      if int(row["measured_pressure"]) == 8]
        _, example = min(candidates, key=lambda item: (item[0], int(item[1]["seed"])))
        case_id = example["case_id"]
        output["illustrative_cases"][family] = {
            "case_id": case_id,
            "measured_pressure": 8,
            **{allocator: {
                "stack_stores": int(builds[case_id, allocator]["mir_spill_stores"]),
                "stack_loads": int(builds[case_id, allocator]["mir_spill_loads"]),
                "median_runtime_us": timings[case_id, allocator] / 1000,
                "trial_runtime_us": [value / 1000 for _, value in sorted(trials[case_id, allocator].items())],
            } for allocator in ("greedy", "fast")},
        }
    return runtime, output


def save(fig, name, figure_dir):
    fig.savefig(figure_dir / f"{name}.pdf", metadata={"CreationDate": None, "ModDate": None})
    plt.close(fig)


def panel_title(ax, title):
    ax.set_title(title, loc="left", pad=8, color=INK)


def footer_legend(fig, handles, *, columns=2, labels=None):
    bottom = 7 / (72 * fig.get_figheight())
    return fig.legend(handles=handles, labels=labels, loc="lower center",
                      bbox_to_anchor=(.55, bottom), ncols=columns, frameon=False,
                      borderaxespad=0, borderpad=.12)


def shared_x_label(fig, axes, text, legend=None):
    # Reserve the same physical gaps even when the figures have different heights.
    points = 72 * fig.get_figheight()
    to_figure = fig.transFigure.inverted()
    gap = 8 / points
    fig.canvas.draw()
    y = 7 / points
    if legend is not None:
        y = legend.get_window_extent().transformed(to_figure).y1 + gap
    label = fig.supxlabel(text, y=y, fontsize=LABEL_SIZE)
    fig.canvas.draw()
    label_top = label.get_window_extent().transformed(to_figure).y1
    tick_bottom = min(tick.get_window_extent().transformed(to_figure).y0
                      for ax in axes for tick in ax.get_xticklabels())
    fig.subplots_adjust(bottom=fig.subplotpars.bottom + label_top + gap - tick_bottom)


def measurement_figure(cases, figure_dir):
    fig, axes = plt.subplots(1, 2, figsize=(6.15, 2.66), sharex=True, sharey=True)
    fig.subplots_adjust(left=.128, right=.975, bottom=.31, top=.853, wspace=.15)
    for ax, family in zip(axes, FAMILIES):
        panel_title(ax, family.title())
        groups = [[int(row["measured_pressure"]) for row in cases[family, level]] for level in LEVELS]
        centers = [median(group) for group in groups]
        lower = [center - min(group) for center, group in zip(centers, groups)]
        upper = [max(group) - center for center, group in zip(centers, groups)]
        ranges = ax.errorbar(
            range(3), centers, yerr=[lower, upper], color=PALETTE["greedy"],
            marker="o", linestyle="-", linewidth=1.25, markersize=5, capsize=3,
        )
        ax.set_axisbelow(True)
        ax.yaxis.grid(color=GRID, linewidth=.6)
        ax.set(xlim=(-.37, 2.37), ylim=(0, 34), yticks=(0, 10, 20, 30))
        ax.set_xticks(range(3), ("4", "12", "24"))
        for i, (center, extension) in enumerate(zip(centers, upper)):
            ax.annotate(f"{center:g}", (i, center + extension), xytext=(0, 6),
                        textcoords="offset points", ha="center", fontsize=10, color=INK)
    axes[0].set_ylabel("Live virtual registers")
    legend = footer_legend(fig, [ranges], columns=1, labels=["Median and observed range"])
    shared_x_label(fig, axes, "Generated accumulators", legend)
    save(fig, "design", figure_dir)


def stack_figure(summary, figure_dir):
    fig, axes = plt.subplots(2, 2, figsize=(6.15, 3.64), sharex=True, sharey=True)
    fig.subplots_adjust(left=.185, right=.972, top=.883, bottom=.283, wspace=.14, hspace=.22)
    scale = LinearSegmentedColormap.from_list("stack_count", ("#F4F9F8", "#ACCECA", PALETTE["greedy"]))
    scale.set_bad(PANEL)
    measures = (("Stores", "mir_spill_stores"), ("Loads", "mir_spill_loads"))
    cells = np.array([
        [
            [
                [summary["groups"][f"{family}/{level}"]["allocators"][allocator][key] for level in LEVELS]
                for allocator in ALLOCATORS
            ]
            for family in FAMILIES
        ]
        for _, key in measures
    ], dtype=float)
    maximum = np.nanmax(cells)
    norm = Normalize(0, maximum)

    for i, (measure, _) in enumerate(measures):
        for j, family in enumerate(FAMILIES):
            ax, matrix = axes[i, j], cells[i, j]
            image = ax.pcolormesh(np.ma.masked_invalid(matrix), cmap=scale, norm=norm,
                                  shading="flat", edgecolors="white", linewidth=1.05)
            if i == 0:
                panel_title(ax, family.title())
            if j == 0:
                ax.set_ylabel(measure, labelpad=9, fontweight="semibold")
            ax.set(xlim=(0, len(LEVELS)), ylim=(len(ALLOCATORS), 0))
            ax.set_xticks(np.arange(len(LEVELS)) + .5, ("Low", "Medium", "High"))
            ax.set_yticks(np.arange(len(ALLOCATORS)) + .5,
                          [ALLOCATOR_LABELS[name] for name in ALLOCATORS])
            ax.spines["bottom"].set_visible(False)
            for cell, value in np.ndenumerate(matrix):
                row, col = cell
                rgb = np.array(scale(norm(value))[:3])
                linear = np.where(rgb <= .04045, rgb / 12.92, ((rgb + .055) / 1.055) ** 2.4)
                luminance = linear @ np.array((.2126, .7152, .0722))
                ax.text(col + .5, row + .5, "—" if np.isnan(value) else f"{value:g}",
                        ha="center", va="center", fontsize=10.25,
                        color="white" if luminance < .179 else "#202B2D")

    color_axis = fig.add_axes([.185, .093, .424, .021])
    colorbar = fig.colorbar(image, cax=color_axis, orientation="horizontal",
                           ticks=[0, 50, 100, 150, maximum])
    colorbar.outline.set_visible(False)
    colorbar.ax.tick_params(labelsize=9.2, pad=2)
    fig.text(.185, .142, "Median instructions per build", fontsize=LABEL_SIZE, color=MUTED)
    fig.text(.968, .104, "—  Unverified", ha="right", va="center", fontsize=LABEL_SIZE, color=MUTED)
    save(fig, "stack", figure_dir)


def tradeoff_figure(cases, builds, summary, figure_dir):
    fig, axes = plt.subplots(1, 2, figsize=(6.15, 3.53), sharex=True, sharey=True)
    fig.subplots_adjust(left=.148, right=.968, top=.801, bottom=.26, wspace=.17)
    records = [
        builds[row["case_id"], allocator]
        for family in FAMILIES for row in cases[family, "high"] for allocator in ALLOCATORS
    ]
    times = [row["ra_pass_median_ms"] for row in records]
    sizes = [int(row["text_section_bytes"]) for row in records]
    require(min(times) > 0, "High-pressure RA readings include an unresolved zero")

    for ax, family in zip(axes, FAMILIES):
        panel_title(ax, family.title())
        ax.set_xscale("log")
        ax.set_xlim(min(times) * .75, max(times) * 1.16)
        ax.set_xticks((.1, .2, .5, 1, 2, 4), ("0.1", "0.2", "0.5", "1", "2", "4"))
        ax.xaxis.set_minor_locator(NullLocator())
        ax.set_ylim(min(sizes) - 105, max(sizes) + 105)
        ax.yaxis.set_major_formatter(StrMethodFormatter("{x:,.0f}"))
        ax.set_axisbelow(True)
        ax.grid(color=GRID, linewidth=.55)
        for allocator in ALLOCATORS:
            rows = [builds[row["case_id"], allocator] for row in cases[family, "high"]]
            x_values = [row["ra_pass_median_ms"] for row in rows]
            y_values = [int(row["text_section_bytes"]) for row in rows]
            color, marker = PALETTE[allocator], MARKERS[allocator]
            ax.scatter(x_values, y_values, marker=marker, facecolors="none",
                       edgecolors=color, s=18, linewidths=.65, zorder=2)
            group = summary["groups"][f"{family}/high"]["allocators"][allocator]
            ax.plot(group["ra_pass_median_ms"], group["text_section_bytes"], marker=marker,
                    color=color, markersize=7.6, linestyle="none", markeredgecolor="white",
                    markeredgewidth=.75, zorder=3)

    allocators = [
        Line2D([], [], marker=MARKERS[a], color=PALETTE[a], linestyle="none",
               markersize=6, label=ALLOCATOR_LABELS[a])
        for a in ALLOCATORS
    ]
    marks = [
        Line2D([], [], marker="o", linestyle="none", markeredgecolor=MUTED,
               markerfacecolor=face, label=label)
        for face, label in (("none", "Individual build"), (MUTED, "Allocator medians"))
    ]
    axes[0].set_ylabel("Generated text size (bytes)")
    fig.legend(handles=allocators, loc="upper center", bbox_to_anchor=(.55, .97),
               ncols=4, frameon=False, borderaxespad=0, borderpad=.12,
               handletextpad=.37, columnspacing=1.4)
    legend = footer_legend(fig, marks)
    shared_x_label(fig, axes, "Allocation-pass time (ms, log scale)", legend)
    save(fig, "cost", figure_dir)


def runtime_figure(runtime, summary, figure_dir):
    fig = plt.figure(figsize=(6.15, 3.38))
    grid = fig.add_gridspec(1, 6, left=.048, right=.97, bottom=.273, top=.846,
                           width_ratios=(.94, 1.95, .61, .19, 1.95, .72), wspace=.10)
    labels, relative, ratio_value, absolute, delta_value = [fig.add_subplot(grid[0, i]) for i in (0, 1, 2, 4, 5)]
    groups = list(zip(CASES, (6, 5, 4, 2, 1, 0)))
    for ax in (labels, relative, ratio_value, absolute, delta_value):
        ax.set_ylim(-.62, 7.04)
        ax.axhline(3.03, color=GRID, linewidth=.75, zorder=0)
    for ax in (labels, ratio_value, delta_value):
        ax.set_axis_off()
    for family, y in zip(FAMILIES, (6.78, 2.70)):
        labels.text(0, y, family.title(), va="center", fontsize=11.5, fontweight="semibold")
    for (_, level), y in groups:
        labels.text(.035, y, level.title(), va="center", fontsize=10, color=MUTED)

    sample_color = "#7B8D92"
    estimate_color = PALETTE["greedy"]
    for i, (ax, values_ax, key, title, unit, null, ticks, xlabel) in enumerate((
        (relative, ratio_value, "ratio", "Runtime ratio", "×", 1,
         (1, 1.5, 2, 2.5, 3), "Fast / Greedy"),
        (absolute, delta_value, "difference_us", "Extra time per call", " µs", 0,
         (-5, 0, 5, 10, 15), "Fast − Greedy (µs)"),
    )):
        panel_title(ax, title)
        ax.set_axisbelow(True)
        ax.set_yticks([])
        ax.set_xticks(ticks)
        ax.xaxis.grid(color=GRID, linewidth=.55)
        ax.set_xlabel(xlabel, labelpad=5)
        ax.axvline(null, color=MUTED, linewidth=.95, linestyle="--", zorder=1)
        series = np.concatenate([runtime[group][i] for group in CASES])
        padding = (max(series) - min(series)) * .055
        ax.set_xlim(min(min(series), ticks[0]) - padding, max(max(series), ticks[-1]) + padding)
        values_ax.set_title("Median", loc="right", pad=8, fontsize=9.6, color=MUTED)
        branch_max = max(summary["groups"][f"branch/{level}"][f"{key}_median"] for level in LEVELS)
        for (family, level), y in groups:
            group = summary["groups"][f"{family}/{level}"]
            center = group[f"{key}_median"]
            low, high = group[f"{key}_ci"]
            samples = runtime[family, level][i]
            jitter = np.random.default_rng(323 + y).uniform(-.22, .22, len(samples))
            ax.scatter(samples, y + jitter, facecolors="none", edgecolors=sample_color,
                       s=11, linewidths=.55, zorder=2)
            ax.hlines(y, low, high, color=estimate_color, linewidth=1.7, zorder=3)
            ax.plot(center, y, marker="o", color=estimate_color, markersize=5.6, linestyle="none",
                    markeredgecolor="white", markeredgewidth=.55, zorder=4)
            highlight = family == "branch" and center == branch_max
            label = f"{center:.2f}{unit}" if i == 0 else f"{center:+.2f}{unit}".replace("-", "−")
            values_ax.text(1, y, label, ha="right", va="center", fontsize=10.3,
                           color=estimate_color if highlight else INK,
                           fontweight="semibold" if highlight else "normal")
    handles = [
        Line2D([], [], marker="o", markerfacecolor="none", markeredgecolor=sample_color,
               linestyle="none", markersize=4.5, label="Individual seed"),
        Line2D([], [], marker="o", color=estimate_color, markersize=4.5, linewidth=1.6,
               label="Median and 95% bootstrap interval"),
    ]
    footer_legend(fig, handles)
    save(fig, "runtime", figure_dir)


def liveness_figure(figure_dir):
    from reportlab.graphics import renderPDF
    from svglib.fonts import FontMap
    from svglib.svglib import svg2rlg

    mono_path = Path(matplotlib.get_data_path()) / "fonts" / "ttf"
    font_map = FontMap()
    font_map.register_font_family("DiagramSans", str(FONT_FILES[0]), bold=str(FONT_FILES[1]))
    font_map.register_font_family("DiagramMono", str(mono_path / "DejaVuSansMono.ttf"))

    svg = (FIGURES / "liveness.svg").read_text(encoding="utf-8")
    variables = dict(re.findall(r"(--[a-z-]+):\s*(#[a-fA-F0-9]{6});", svg))
    svg = re.sub(r":root\s*\{[^}]+\}", "", svg)
    svg = re.sub(r"var\((--[a-z-]+)\)", lambda match: variables[match[1]], svg)
    svg = svg.replace('"Source Sans 3", sans-serif', "DiagramSans")
    svg = svg.replace('"DejaVu Sans Mono", "Cascadia Mono", monospace', "DiagramMono")
    svg = svg.replace("font-weight: 600", "font-weight: bold")
    diagram = svg2rlg(BytesIO(svg.encode("utf-8")), font_map=font_map)
    require(diagram is not None, "Unable to read the liveness schematic")
    renderPDF.drawToFile(diagram, str(figure_dir / "liveness.pdf"),
                         title="Live ranges in a straight-line block")


def native_figure(summary, figure_dir):
    fig, axes = plt.subplots(1, 2, figsize=(6.15, 2.35), sharey=True)
    fig.subplots_adjust(left=.14, right=.973, bottom=.275, top=.855, wspace=.19)
    group = summary["groups"]["branch/high"]["allocators"]
    allocators = ("greedy", "basic", "pbqp")
    panels = (
        ("Native spills", [group[a][f"{a}_num_spills"] for a in allocators], (0, 20, 40, 60)),
        ("MIR stack stores", [group[a]["mir_spill_stores"] for a in allocators], (0, 50, 100, 150)),
    )
    for ax, (title, values, ticks) in zip(axes, panels):
        panel_title(ax, title)
        ax.set(xlim=(0, max(v for v in values if v is not None) * 1.22), ylim=(2.56, -.56))
        ax.set_xticks(ticks)
        ax.set_axisbelow(True)
        ax.xaxis.grid(color=GRID, linewidth=.6)
        ax.set_yticks(range(len(allocators)), [ALLOCATOR_LABELS[a] for a in allocators])
        for y, (allocator, value) in enumerate(zip(allocators, values)):
            if value is None:
                ax.text(.045, y, "Unverified", transform=ax.get_yaxis_transform(),
                        color=MUTED, va="center", fontsize=10)
                continue
            ax.barh(y, value, height=.51, color=PALETTE[allocator], zorder=2)
            ax.annotate(f"{value:g}", (value, y), textcoords="offset points", xytext=(5, 0),
                        fontsize=10.4, fontweight="semibold", va="center", color=INK)
    shared_x_label(fig, axes, "Median count per build")
    save(fig, "native", figure_dir)


def case_figure(summary, figure_dir):
    fig, axes = plt.subplots(1, 2, figsize=(6.15, 3.04), sharex=True, sharey=True)
    fig.subplots_adjust(left=.136, right=.972, top=.865, bottom=.29, wspace=.15)
    examples = summary["illustrative_cases"]
    styles = (("greedy", "-"), ("fast", "--"))
    timings = [value for example in examples.values() for allocator, _ in styles
               for value in example[allocator]["trial_runtime_us"]]
    left, right = min(timings) - .55, max(timings) + .55
    for ax, (family, example) in zip(axes, examples.items()):
        seed = example["case_id"].rsplit("_s", 1)[1]
        panel_title(ax, f"{family.title()} (seed {seed})")
        ax.set(xlim=(left, right), ylim=(-.015, 1.045))
        ax.set_xticks((6, 8, 10, 12, 14, 16))
        ax.set_yticks((0, .25, .5, .75, 1))
        ax.yaxis.set_major_formatter(PercentFormatter(xmax=1, decimals=0))
        ax.set_axisbelow(True)
        ax.yaxis.grid(color=GRID, linewidth=.6)
        for allocator, linestyle in styles:
            case = example[allocator]
            color = PALETTE[allocator]
            values = sorted(case["trial_runtime_us"])
            probabilities = np.arange(1, len(values) + 1) / len(values)
            ax.step([left, *values, right], [0, *probabilities, 1], where="post",
                    color=color, linestyle=linestyle, linewidth=1.65)
            ax.plot(case["median_runtime_us"], .5, marker=MARKERS[allocator], color=color,
                    markersize=5.9, markeredgecolor="white", markeredgewidth=.58)
    legend = [Line2D([], [], color=PALETTE[a], linestyle=line, marker=MARKERS[a],
                     label=ALLOCATOR_LABELS[a]) for a, line in styles]
    axes[0].set_ylabel("Trials at or below time")
    legend_artist = footer_legend(fig, legend)
    shared_x_label(fig, axes, "Time per call (µs)", legend_artist)
    save(fig, "cases", figure_dir)


def main():
    FIGURES.mkdir(exist_ok=True)
    cases, builds, trials = load_run()
    timings = {key: median(samples.values()) for key, samples in trials.items()}
    runtime, summary = summarize(cases, builds, timings, trials)
    (HERE / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    liveness_figure(FIGURES)
    measurement_figure(cases, FIGURES)
    stack_figure(summary, FIGURES)
    native_figure(summary, FIGURES)
    tradeoff_figure(cases, builds, summary, FIGURES)
    runtime_figure(runtime, summary, FIGURES)
    case_figure(summary, FIGURES)


if __name__ == "__main__":
    main()
