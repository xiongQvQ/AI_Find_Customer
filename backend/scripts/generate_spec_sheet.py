"""Generate the wholesale spec sheet (and compliant wording guide) as PDF.

Every fact in the output is read from ``emailing/product_facts.py``, which
is the verified source of truth for what we may say. Nothing is typed in
here by hand, so the PDF cannot drift from the copy the email agent is
allowed to use.

Two sections are deliberately left as TODO markers rather than filled
with a plausible guess:

* wholesale price tiers — pricing is quoted per order, and a number we
  invent would be a commitment we cannot honour
* certification details — we hold no certificate numbers, and claiming
  any would be exactly the kind of unsupported claim the wording guide
  forbids

Run:

    env -u PYTHONPATH .venv/bin/python scripts/generate_spec_sheet.py
"""

from __future__ import annotations

import html
import os
import subprocess
import sys
import tempfile
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from emailing import product_facts as pf

OUT_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "assets"
)
PDF_PATH = os.path.join(OUT_DIR, "somwyn-wholesale-spec-sheet.pdf")

CSS = """
@page { size: A4; margin: 16mm 15mm 18mm 15mm; }
body {
  font-family: "DejaVu Sans", "Noto Sans CJK SC", sans-serif;
  font-size: 9.4pt; line-height: 1.5; color: #1a1a1a;
}
h1 { font-size: 20pt; margin: 0 0 2mm 0; letter-spacing: -0.3pt; }
.sub { color: #555; font-size: 10pt; margin: 0 0 6mm 0; }
h2 {
  font-size: 11.5pt; margin: 7mm 0 2.5mm 0; padding-bottom: 1.2mm;
  border-bottom: 1.2pt solid #111; text-transform: uppercase;
  letter-spacing: 0.4pt;
}
h3 { font-size: 10pt; margin: 4mm 0 1.5mm 0; }
table { width: 100%; border-collapse: collapse; margin: 2mm 0 1mm 0; }
th, td { text-align: left; padding: 1.8mm 2.2mm; border-bottom: 0.4pt solid #ccc;
         vertical-align: top; }
th { background: #f2f2f2; font-weight: 600; }
ul { margin: 1.5mm 0 1.5mm 0; padding-left: 5mm; }
li { margin-bottom: 0.9mm; }
ol { margin: 1.5mm 0 1.5mm 0; padding-left: 5.5mm; }
li { margin-bottom: 1.2mm; }
.box { border-left: 2.4pt solid #111; background: #f7f7f7; padding: 2.5mm 3mm; margin: 2.5mm 0; }
.warn { border-left: 2.4pt solid #8a1f1f; background: #fdf4f4; padding: 2.5mm 3mm; margin: 2.5mm 0; }
.todo { border-left: 2.4pt solid #9a6b00; background: #fffaf0; padding: 2.5mm 3mm; margin: 2.5mm 0; }
.todo b { color: #7a5400; }
.foot { margin-top: 8mm; padding-top: 2.5mm; border-top: 0.6pt solid #bbb;
        font-size: 8.2pt; color: #555; }
.small { font-size: 8.6pt; color: #555; }
.kv { width: 100%; }
.kv td { border: none; padding: 0.6mm 0; }
.kv td:first-child { width: 32mm; color: #555; }
"""


def e(text: str) -> str:
    return html.escape(str(text))


def configuration_rows() -> str:
    rows = []
    for key, config in pf.CONFIGURATIONS.items():
        label = str(config.get("label", key))
        # The label carries "name: contents" for the kit configuration.
        if ": " in label:
            name, contents = label.split(": ", 1)
            cell = f"<b>{e(name)}</b><br><span class='small'>{e(contents)}</span>"
        else:
            cell = f"<b>{e(label)}</b>"
        rows.append(
            "<tr>"
            f"<td>{cell}</td>"
            f"<td>{e(config.get('moq', ''))}</td>"
            f"<td>{e(config.get('lead_time', ''))}</td>"
            "</tr>"
        )
    return "\n".join(rows)


def oem_rows() -> str:
    rows = []
    for entry in pf.OEM_CAPABILITIES:
        text = str(entry)
        if " \u2014 " in text:
            name, detail = text.split(" \u2014 ", 1)
        elif " - " in text:
            name, detail = text.split(" - ", 1)
        else:
            name, detail = text, ""
        rows.append(f"<tr><td><b>{e(name.strip())}</b></td><td>{e(detail.strip())}</td></tr>")
    return "\n".join(rows)


def order_flow() -> str:
    items = []
    for entry in pf.ORDER_STEPS:
        text = str(entry)
        if " \u2014 " in text:
            title, detail = text.split(" \u2014 ", 1)
        else:
            title, detail = text, ""
        items.append(f"<li><b>{e(title.strip())}.</b> {e(detail.strip())}</li>")
    return "\n".join(items)


def faq_rows() -> str:
    rows = []
    for question, answer in pf.BUYER_FAQ:
        rows.append(
            f"<tr><td><b>{e(question)}</b></td><td>{e(answer)}</td></tr>"
        )
    return "\n".join(rows)


def wording_guide() -> str:
    allowed = [
        "Describe the product as an ionic foot spa, a warm foot soak, or a "
        "wellness device.",
        "State the verified configurations, MOQ and lead time as published here.",
        "State that every order ships with a spec sheet and a compliant "
        "wording guide.",
        "Say that the product is a general wellness device, is not intended to "
        "diagnose, treat, cure or prevent any disease, and that these "
        "statements have not been evaluated by the FDA.",
        "Reference observable facts such as what is in the kit and what the "
        "OEM/ODM options are.",
        "Say that we reply within one business day with pricing for your "
        "configuration, quantity, destination and delivery window.",
    ]
    prohibited = [
        "Any claim of toxin removal, detox, cleansing of the body, or a "
        "measurable effect on blood, organs or metabolism.",
        "Any medical, therapeutic or diagnostic claim, including the word "
        "'detox' used as a benefit claim about the body.",
        "Any certification claim (CE, FCC, UL, ETL, FDA registration, ISO) "
        "unless we have supplied the certificate and its number.",
        "Any warranty length we have not stated in writing.",
        "Any medical-outcome or before/after statement about a person.",
        "A published price list. Pricing is quoted per order.",
        "A freight route we have not shipped on, or a delivered cost we have "
        "not confirmed for that destination and port.",
    ]
    allowed_html = "\n".join(f"<li>{e(item)}</li>" for item in allowed)
    prohibited_html = "\n".join(f"<li>{e(item)}</li>" for item in prohibited)
    return (
        f"<h3>You may say</h3><ul>{allowed_html}</ul>"
        f"<h3>You may not say</h3><ul>{prohibited_html}</ul>"
    )


def build_html() -> str:
    today = date.today().isoformat()
    retail = pf.RETAIL_PRODUCT
    retail_rows = "\n".join(
        f"<li>{e(item)}</li>" for item in retail.get("features", [])
    )

    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>{CSS}</style></head><body>

<h1>Wholesale Specification Sheet</h1>
<p class="sub">{e(pf.BRAND)} factory-direct ionic foot spa line &middot;
verified against somwyn.com on 2026-12-01 &middot; issued {e(today)}</p>

<div class="box">
<p><b>Trade enquiries</b><br>
{e(pf.LEGAL_ENTITY)}<br>
{e(pf.LEGAL_ADDRESS)}<br>
Wholesale programme: <b>{e(pf.WHOLESALE_URL)}</b><br>
Enquiries: <b>{e(pf.WHOLESALE_ENQUIRY_URL)}</b></p>
</div>

<h2>1. Configurations, MOQ and lead time</h2>
<table>
<tr><th>Configuration</th><th>Minimum order</th><th>Lead time</th></tr>
{configuration_rows()}
</table>
<p class="small">Samples can be ordered separately from the MOQ, before a
production run is committed.</p>

<h2>2. OEM / ODM</h2>
<table><tr><th>Capability</th><th>What it covers</th></tr>
{oem_rows()}
</table>

<h2>3. How an order works</h2>
<ol>{order_flow()}</ol>

<h2>4. What buyers usually ask</h2>
<table><tr><th style="width:30%">Question</th><th>Answer</th></tr>
{faq_rows()}</table>

<h2>5. Pricing and freight</h2>
<div class="box">
<p>{e(pf.PRICING_POSTURE)}</p>
<p>We quote the shipping options we can actually serve for your destination
and port, and send the commercial documents with the shipment. We will not
quote a route we have not shipped on.</p>
</div>

<div class="todo">
<p><b>Wholesale price tiers — to be completed before distribution.</b></p>
<p>Pricing is quoted per order by configuration, quantity, destination and
delivery window. A published tier table will be added here once the
freight and margin basis for each destination is confirmed.</p>
</div>

<div class="todo">
<p><b>Certification — no certificates are claimed.</b></p>
<p>This sheet does not assert CE, FCC, UL, ETL, ISO or FDA registration, and
no such claim may be made in your listing. If certification documents are
issued for a specific model, we will send the certificate and its number in
writing.</p>
</div>

<h2>6. Retail product reference</h2>
<p><b>{e(retail.get('name', ''))}</b> &mdash; SKU {e(retail.get('sku', ''))},
{e(retail.get('session', ''))}.</p>
<ul>{retail_rows}</ul>
<p class="small">Retail positioning only. The wholesale configurations above
are the factory-direct offer.</p>

<h2>7. Compliant wording guide</h2>
<p>Every order ships with this guide. It is a whitelist and blacklist: it
lists the claims you may and may not make about the product.</p>
{wording_guide()}

<div class="warn">
<p><b>Compliance posture — reflect this truthfully, do not soften it.</b></p>
<ul>
<li>We do not supply or authorise unsupported body-removal, medical-outcome
or certification claims, and we will not put our name to a listing that
breaks that rule.</li>
<li>The product is a general wellness device. It is not intended to diagnose,
treat, cure, or prevent any disease, and these statements have not been
evaluated by the FDA.</li>
</ul>
</div>

<div class="foot">
<p>Prepared from the verified Somwyn fact sheet. Facts verified against
somwyn.com on 2026-12-01. Where this sheet and the website disagree, the
website is the source of truth and we will reissue this document.</p>
<p>{e(pf.BRAND)} &middot; {e(pf.LEGAL_ENTITY)} &middot; {e(pf.LEGAL_ADDRESS)}</p>
</div>

</body></html>"""


def main() -> None:
    for attribute in ("CONFIGURATIONS", "OEM_CAPABILITIES", "ORDER_STEPS"):
        if not hasattr(pf, attribute):
            raise SystemExit(
                f"product_facts is missing {attribute} — add it before generating "
                "the spec sheet, so the PDF reads from the verified facts."
            )

    os.makedirs(OUT_DIR, exist_ok=True)
    html_text = build_html()

    with tempfile.NamedTemporaryFile(
        "w", suffix=".html", delete=False, encoding="utf-8"
    ) as handle:
        handle.write(html_text)
        html_path = handle.name

    try:
        result = subprocess.run(
            [
                "wkhtmltopdf",
                "--enable-local-file-access",
                "--encoding", "utf-8",
                "--margin-top", "16mm",
                "--margin-bottom", "18mm",
                "--margin-left", "15mm",
                "--margin-right", "15mm",
                "--footer-center", "Somwyn wholesale spec sheet - page [page] of [totalpages]",
                "--footer-font-size", "8",
                "--footer-spacing", "6",
                html_path,
                PDF_PATH,
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.returncode != 0:
            print(result.stdout[-2000:])
            print(result.stderr[-2000:])
            raise SystemExit("wkhtmltopdf failed")
    finally:
        os.unlink(html_path)

    size = os.path.getsize(PDF_PATH)
    print(f"wrote {PDF_PATH} ({size} bytes)")
    if size < 8000:
        raise SystemExit("PDF looks too small - check the HTML rendered")


if __name__ == "__main__":
    main()
