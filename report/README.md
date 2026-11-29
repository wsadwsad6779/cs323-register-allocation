# CS323 register-allocation report

The PDF uses ACM's `acmart` 2.21 journal class in `acmsmall` format. The class sets the Libertine body type, heading typography, margins, and page dimensions. The `nonacm` class option applies ACM typesetting to the course report. The local `ACM-Reference-Format-Sequential.bst` keeps the standard reference entry formatting and numbers references in first-citation order. The course recommends up to 18 pages of text and figures plus up to four reference pages.

To replace the group label on the title page, create `authors.tex` next to the main source with the three authors' `\author` and applicable `\affiliation` commands in order. Review the AI-use section for contributions from earlier project stages.

With Python, NumPy, Matplotlib, ReportLab, and svglib installed, run the figure generator from this directory. The course figures use the same colors and marker shapes for each allocator. The SVG conversion was verified with ReportLab 4.5.1 and svglib 1.5.1.

    python analyze.py

Build the paper in a current TeX Live or MiKTeX installation containing `acmart` 2.21.

    latexmk -xelatex register-allocation.tex

The PDF was built with Tectonic's XeTeX engine using the unmodified class from the TeX Live [acmart package archive](https://mirrors.mit.edu/CTAN/systems/texlive/tlnet/archive/acmart.tar.xz). If the local Tectonic bundle contains an older ACM class, place the current distribution's `acmart.cls` beside the source and run `tectonic register-allocation.tex`.

The script reads the three CSVs in `../cs323-register-allocation/data/exports/runs/full_20261123T175725/`. It checks the case matrix, IR hashes, pass timings, trial status, and checksums before creating `summary.json` and the seven vector PDF figures. The export stores the five raw pass times in `ra_pass_ms_samples` and their per-build median in `ra_pass_ms`. The analysis verifies that the two fields agree and uses the median of the 20 builds in each allocator, workload, and pressure group. The summary records the CSV hashes, timing and bootstrap settings, per-group estimates, verification coverage, and trial-level times for the cases featured in Figure 7. The figures embed [Source Sans 3 v3.052](https://github.com/adobe-fonts/source-sans/releases/tag/3.052R), with the fonts and their license stored in `assets/source-sans/`. The live-range schematic in `figures/liveness.svg` uses DejaVu Sans Mono for code and variable names. The compile export indexes the original MIR and assembly on the experiment machine. Figure regeneration uses the CSV exports.

The preparation workflow used scientific writing and visualization guidance from Timothy Kassis, Vinayak Agarwal, Yuhuan He, Darshil Patel, and Aubrey M. Brueckner (2026), [Scientific Agent Skills: A Library of Procedural Knowledge for Research Agents](https://doi.org/10.48550/arXiv.2609.00065).

The [ACM template instructions](https://www.acm.org/publications/authors/submissions) were checked on 2026-11-26 and returned HTTP 403 in the browsing environment. The [class documentation](https://ctan.math.illinois.edu/macros/latex/contrib/acmart/acmart.pdf) and [ACM's published journal-template guidance](https://cscw.acm.org/2026/papers.html) support the `acmsmall` choice. The version was checked against the [CTAN ACM class listing](https://ctan.org/pkg/acmart).
