"""HTML/CSS templates for the research report.

Held as Python constants rather than loose files on disk: the report must be
byte-identical whether run from source or from a PyInstaller bundle, and
constants avoid a data-file lookup that could silently resolve differently
when frozen.
"""

from __future__ import annotations

#: Verbatim standing disclaimer (§1.6). Must not be reworded.
DISCLAIMER = (
    "This report is an automated analytical summary for research purposes "
    "only. It is not investment advice, not a recommendation, and not an "
    "offer. Figures derive from third-party data that may be delayed or "
    "inaccurate; forward-looking figures (analyst targets, indicated "
    "dividends) are opinions/estimates, not guarantees. Past performance "
    "does not indicate future results."
)

PERFORMANCE_NOTE = "Past performance does not indicate future results."

REPORT_CSS = """
:root {
  --ink: #1c1e21; --muted: #5a6472; --rule: #d8dce2; --accent: #1f4e79;
  --warn-bg: #fff6e5; --warn-edge: #e09f3e; --pos: #2a7f45; --neg: #b3261e;
  --panel: #f7f8fa;
}
* { box-sizing: border-box; }
body {
  font-family: -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  color: var(--ink); background: #eef0f3; margin: 0; padding: 24px;
  line-height: 1.45; font-size: 14px;
}
.page { max-width: 1120px; margin: 0 auto; background: #fff; padding: 40px 48px;
        box-shadow: 0 1px 6px rgba(0,0,0,.12); }
h1 { font-size: 26px; margin: 0 0 4px; }
h2 { font-size: 19px; margin: 34px 0 10px; padding-bottom: 6px;
     border-bottom: 2px solid var(--accent); }
h3 { font-size: 15px; margin: 20px 0 8px; color: var(--accent); }
.sub { color: var(--muted); font-size: 13px; margin-bottom: 4px; }
.disclaimer { background: var(--panel); border-left: 4px solid var(--accent);
              padding: 12px 16px; font-size: 12px; color: var(--muted);
              margin: 18px 0; }
.warn { background: var(--warn-bg); border-left: 4px solid var(--warn-edge);
        padding: 8px 12px; margin: 8px 0; font-size: 12.5px; }
.caveat { color: var(--muted); font-size: 12px; font-style: italic; margin: 8px 0; }
.dataquality { color: var(--muted); font-size: 12px; background: var(--panel);
        border: 1px solid var(--border); border-radius: 6px; padding: 6px 12px; margin: 4px 0 12px; }
.dashline { color: var(--muted); font-size: 12.5px; margin: 6px 0; }
nav.toc { background: var(--panel); padding: 14px 20px; margin: 18px 0; }
nav.toc ol { margin: 6px 0 0; padding-left: 22px; columns: 2; }
nav.toc a { color: var(--accent); text-decoration: none; }
nav.toc a:hover { text-decoration: underline; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(168px, 1fr));
        gap: 12px; margin: 16px 0; }
.metric { border: 1px solid var(--rule); border-radius: 6px; padding: 10px 12px;
          background: #fff; }
.metric .value { font-size: 20px; font-weight: 600; display: block; }
.metric .label { font-size: 11px; color: var(--muted); display: block; margin-top: 2px; }
.metric .ctx { font-size: 11px; color: var(--muted); display: block; }
table { border-collapse: collapse; width: 100%; margin: 12px 0; font-size: 12px; }
th, td { padding: 5px 8px; border-bottom: 1px solid var(--rule); text-align: right;
         white-space: nowrap; }
th { background: var(--panel); font-weight: 600; position: sticky; top: 0; }
th.group { background: var(--accent); color: #fff; text-align: center;
           position: static; }
td.txt, th.txt { text-align: left; }
td.na { color: #9aa2ad; }
tr:hover td { background: #f4f7fb; }
.pos { color: var(--pos); }
.neg { color: var(--neg); }
img.chart { max-width: 100%; height: auto; display: block; margin: 14px 0;
            border: 1px solid var(--rule); }
.legend { font-size: 11px; color: var(--muted); margin: 6px 0 14px; }
.prov td, .prov th { white-space: normal; }
dl.glossary { margin: 8px 0; display: grid; grid-template-columns: minmax(160px, 220px) 1fr;
              gap: 4px 18px; align-items: baseline; }
dl.glossary dt { font-weight: 600; color: var(--ink); font-size: 12.5px; }
dl.glossary dd { margin: 0; color: var(--ink); font-size: 12.5px; }
footer { margin-top: 30px; padding-top: 14px; border-top: 1px solid var(--rule);
         font-size: 11px; color: var(--muted); }
@media print {
  body { background: #fff; padding: 0; font-size: 10.5px; }
  .page { box-shadow: none; max-width: none; padding: 0; }
  h2 { break-after: avoid; page-break-after: avoid; }
  h2, h3 { break-inside: avoid; }
  table, img.chart, .metric, .grid { break-inside: avoid; page-break-inside: avoid; }
  tr { break-inside: avoid; page-break-inside: avoid; }
  thead { display: table-header-group; }
  tfoot { display: table-footer-group; }
  th { position: static; }
  nav.toc { break-after: page; page-break-after: always; }
  a { color: var(--ink); text-decoration: none; }
  @page { margin: 14mm; }
  .section { break-before: auto; }
  /* keep each term with its definition when the glossary spans a page break */
  dl.glossary dt, dl.glossary dd { break-inside: avoid; page-break-inside: avoid; }
}
"""
