"""Self-contained, offline HTML reporting."""

from html import escape
import json

STYLE = """
:root { color-scheme: light dark; font: 16px/1.55 system-ui, sans-serif;
  --paper: light-dark(#eef1f5,#151b24); --panel: light-dark(#fff,#1e2633);
  --ink: light-dark(#17202d,#edf2f7); --muted: light-dark(#46566a,#bac7d7);
  --line: light-dark(#d7e0eb,#3c4b5e); --accent: light-dark(#135b81,#93d6fc); }
* { box-sizing: border-box; }
body { background: var(--paper); color: var(--ink); margin: 0; }
main { max-width: 1440px; padding: clamp(16px,4vw,52px); margin: auto; }
h1 { font-size: clamp(1.85rem, 4vw, 3rem); line-height: 1.1; margin: 0 0 18px; }
h2 { font-size: 1.2rem; margin: 0 0 12px; }
p { max-width: 78ch; color: var(--muted); }
section { margin: 16px 0; padding: 18px; background: var(--panel); border: 1px solid var(--line);
  border-radius: 12px; }
nav { display: flex; gap: 16px; flex-wrap: wrap; margin: 20px 0; }
a { color: var(--accent); }
label { display: block; margin-bottom: 12px; font-size: .9rem; }
input, select { padding: 6px 8px; background: var(--panel); color: var(--ink);
  border: 1px solid var(--line); border-radius: 5px; max-width: 100%; }
.scroll { overflow: auto; max-height: 424px; }
table { border-collapse: collapse; font-size: .85rem; width: 100%; }
th { background: var(--panel); position: sticky; top: 0; text-align: left; }
td, th { border-bottom: 1px solid var(--line); padding: 7px 9px; white-space: nowrap; }
th button { font: inherit; font-weight: 650; border: 0; background: none; cursor: pointer; color: var(--accent); padding: 0; }
td span { font-variant-numeric: tabular-nums; }
svg { width: 100%; max-width: 880px; height: auto; color: var(--muted); }
svg text { fill: currentColor; font-size: 13px; }
svg path { stroke: var(--line); }
svg polyline { stroke: var(--accent); fill: none; stroke-width: 3; }
"""

SCRIPT = """
for (const section of document.querySelectorAll('section')) {
  const input = section.querySelector('input[type=search]');
  if (input) {
    const body = section.querySelector('tbody');
    input.addEventListener('input', () => {
      const tokens = input.value.toLowerCase().trim().split(/\\s+/);
      for (const row of body.rows) {
        const text = row.textContent.toLowerCase();
        row.hidden = tokens.some(token => !text.includes(token));
      }
    });
    for (const [index, header] of Array.from(section.querySelectorAll('th')).entries()) {
      header.querySelector('button').addEventListener('click', () => {
        const direction = header.getAttribute('aria-sort') === 'ascending' ? -1 : 1;
        for (const th of section.querySelectorAll('th')) th.removeAttribute('aria-sort');
        header.setAttribute('aria-sort', direction === 1 ? 'ascending' : 'descending');
        const sorted = Array.from(body.rows).sort((a, b) => {
          const left = a.cells[index], right = b.cells[index];
          const x = left.firstElementChild?.dataset.number, y = right.firstElementChild?.dataset.number;
          if (!left.textContent || !right.textContent) return Number(!left.textContent) - Number(!right.textContent);
          return direction * (x !== undefined && y !== undefined ? x - y :
            left.textContent.localeCompare(right.textContent, undefined, {numeric: true}));
        });
        body.append(...sorted);
      });
    }
  }
  const select = section.querySelector('select[data-curves]');
  if (select) {
    const data = JSON.parse(select.dataset.curves);
    const draw = () => {
      const values = data[select.value];
      section.querySelector('polyline').setAttribute('points', values.map((y, x) =>
        [45 + 700 * x / (values.length - 1), 211 - 186 * y].join(',')).join(' '));
      section.querySelector('svg title').textContent = select.value;
    };
    select.addEventListener('change', draw);
    draw();
  }
}
"""


def curve_chart(title, curves):
    options = "".join(f"<option>{escape(name)}</option>" for name in curves)
    return (f"<section><h2>{escape(title)}</h2><label>Listening curve "
            f'<select data-curves="{escape(json.dumps(curves), quote=True)}">{options}</select></label>'
            '<svg viewBox="0 0 770 250" role="img"><title>Cumulative listening</title>'
            '<path d="M45 25V211H745 M45 118H745 M45 25H745" fill="none"/>'
            '<text x="8" y="29">100%</text><text x="8" y="122">50%</text><text x="8" y="214">0%</text>'
            '<text x="45" y="232">Discovery</text><text x="674" y="232">Lifecycle end</text>'
            '<polyline points=""/></svg></section>')


def page(title, intro, sections):
    title = escape(title)
    paragraphs = "".join(f"<p>{escape(line)}</p>" for line in intro)
    return (f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1"><title>{title}</title><style>{STYLE}</style>'
            f'<main><h1>{title}</h1>{paragraphs}<nav aria-label="Reports">'
            '<a href="annual_review.html">Annual review</a><a href="listening_behavior.html">Listening behavior</a>'
            '<a href="validation.html">Model validation</a><a href="data_quality.html">Data quality</a>'
            f'</nav>{"".join(sections)}</main><script>{SCRIPT}</script></html>')
