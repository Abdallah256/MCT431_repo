"""Join the course sources into one offline page: docs/MCT431_Concepts_From_Zero.html.

Run make_assets.py first (it reads the project's real results and logs), then this file.
"""
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "MCT431_Concepts_From_Zero.html"
JS = ["c0.js", "assets.js", "core.js", "w1.js", "w2.js", "w3.js", "w4.js",
      "l0.js", "l1.js", "l2.js", "l3.js", "l4.js", "gloss.js"]

css = (HERE / "style.css").read_text(encoding="utf-8")
js = "\n".join((HERE / f).read_text(encoding="utf-8") for f in JS) + "\nboot();\n"
assert "</script" not in js.lower() and "</style" not in css.lower()

html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MCT431 networks from zero</title>
<style>
{css}
</style>
</head>
<body>
<noscript>This course needs JavaScript switched on in the browser. It works offline and loads nothing from the network.</noscript>
<script>
{js}
</script>
</body>
</html>
"""
OUT.write_text(html, encoding="utf-8")
print(f"{OUT}  {OUT.stat().st_size / 1024:.0f} KB")
