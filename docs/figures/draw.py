"""Draws the README and writeup figures. Run: python docs/figures/draw.py

Needs Pillow and the Windows fonts Bahnschrift, Segoe UI and Consolas.
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).parent
S = 2  # supersampling: coordinates below are half the saved pixels
PAPER, INK, MUTED, RULE = (251, 252, 253), (23, 30, 41), (86, 96, 112), (205, 212, 222)
BLUE, RED = (27, 79, 196), (179, 48, 36)


def font(size, kind="text"):
  name = {"head": "bahnschrift.ttf", "text": "segoeui.ttf", "mono": "consola.ttf"}[kind]
  face = ImageFont.truetype("C:/Windows/Fonts/" + name, size * S)
  if kind == "head":
    face.set_variation_by_name("SemiBold")
  return face


class Sheet:

  def __init__(self, width=1600, height=900):
    self.size = (width, height)
    self.image = Image.new("RGB", (width * S, height * S), PAPER)
    self.d = ImageDraw.Draw(self.image)

  def text(self, x, y, value, size=26, color=INK, kind="text", anchor="la"):
    self.d.text((x * S, y * S), value, font=font(size, kind), fill=color, anchor=anchor)
    assert self.d.textbbox((x * S, y * S), value, font(size, kind), anchor)[2] <= self.size[0] * S, value

  def title(self, head, sub):
    self.text(72, 52, head, 46, kind="head")
    self.text(72, 118, sub, 26, MUTED)

  def line(self, *points, color=INK, width=2):
    self.d.line([(x * S, y * S) for x, y in points], fill=color, width=width * S, joint="curve")

  def arrow(self, *points, color=INK):
    self.line(*points, color=color)
    (ax, ay), (bx, by) = points[-2], points[-1]
    n = ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5
    ux, uy = (bx - ax) / n, (by - ay) / n
    head = [(bx, by), (bx - 14 * ux + 6 * uy, by - 14 * uy - 6 * ux),
            (bx - 14 * ux - 6 * uy, by - 14 * uy + 6 * ux)]
    self.d.polygon([(x * S, y * S) for x, y in head], fill=color)

  def rect(self, x0, y0, x1, y1, outline=INK, fill=None, width=2):
    self.d.rectangle((x0 * S, y0 * S, x1 * S, y1 * S), outline=outline, fill=fill, width=width * S)

  def dot(self, x, y, r, color):
    self.d.ellipse(((x - r) * S, (y - r) * S, (x + r) * S, (y + r) * S), fill=color)

  def block(self, x0, y0, x1, y1, head, detail="", color=INK):
    self.rect(x0, y0, x1, y1, color, (255, 255, 255))
    mid = (y0 + y1) / 2
    self.text(x0 + 24, mid - (16 if detail else 0), head, 30, color, "head", "lm")
    if detail:
      self.text(x0 + 24, mid + 22, detail, 22, MUTED, anchor="lm")

  def save(self, name):
    self.image.save(OUT / name, optimize=True)


def architecture():
  s = Sheet()
  s.title('Figure 1. A gate stands between the model and "done"',
          "One agent loop. The gate can send work back twice, then the task finishes anyway.")
  s.block(72, 420, 352, 540, "Task", "and project files")
  s.block(472, 420, 792, 540, "Agent loop", "one model, one conversation", BLUE)
  s.block(472, 220, 792, 320, "Model")
  s.arrow((352, 480), (472, 480))
  s.arrow((612, 420), (612, 320))
  s.arrow((652, 320), (652, 420))
  # A single bus, so the loop's tools read as one set.
  tools = [("Documents", "read files, zoom into drawings", 230),
           ("Shell and MCP", "run code, call project tools", 370),
           ("Ledger", "quoted inputs, assumptions, unit math", 510),
           ("Deliverables", "the files the task asks for", 650)]
  s.line((792, 480), (840, 480))
  s.line((840, 280), (840, 700))
  for head, detail, y in tools:
    s.arrow((840, y + 50), (896, y + 50))
    s.block(896, y, 1368, y + 100, head, detail, BLUE if head == "Ledger" else INK)
  s.arrow((1132, 750), (1132, 802))
  s.block(896, 802, 1368, 872, "Final gate", color=RED)
  s.arrow((896, 837), (632, 837), (632, 540), color=RED)
  s.text(764, 805, "problems go back", 24, RED, anchor="ma")
  s.arrow((1368, 837), (1420, 837), color=INK)
  s.text(1434, 837, "Summary", 30, kind="head", anchor="lm")
  s.save("architecture.png")


def score_vs_cost():
  s = Sheet()
  s.title("Figure 2. More requests, no better score",
          "wind-diaphragm-shear, gemini-3.5-flash-lite, one trial per point")
  x0, x1, y0, y1 = 170, 1500, 730, 220
  px = lambda r: x0 + r / 200 * (x1 - x0)
  py = lambda v: y0 - v / 0.06 * (y0 - y1)
  s.text(72, 172, "Score", 24, MUTED)
  for i in range(7):
    s.line((x0, py(i / 100)), (x1, py(i / 100)), color=RULE, width=1)
    s.text(x0 - 20, py(i / 100), f"{i / 100:.2f}", 24, MUTED, anchor="rm")
  s.line((x0, y0), (x1, y0))
  for r in range(0, 201, 50):
    s.line((px(r), y0), (px(r), y0 + 10))
    s.text(px(r), y0 + 22, str(r), 24, MUTED, anchor="ma")
  s.text((x0 + x1) / 2, y0 + 72, "Model requests (cost)", 26, MUTED, anchor="ma")
  points = [("A", "before the stricter rules", 65, 0.048, BLUE, -92),
            ("B", "ledger and checklist required", 180, 0.035, RED, -120),
            ("C", "checklist runs its checks", 144, 0.033, RED, 34)]
  for letter, label, requests, score, color, dy in points:
    x, y = px(requests), py(score)
    s.dot(x, y, 12, color)
    anchor = "ra" if letter == "B" else "ma"
    tx = x + 14 if letter == "B" else x
    s.text(tx, y + dy, f"{letter}  {score:.3f} at {requests} requests", 28, color, "head", anchor)
    s.text(tx, y + dy + 38, label, 23, MUTED, anchor=anchor)
  s.text(72, 868, "Not plotted: one run scored 0.000 when the model service was overloaded.", 22, MUTED,
         anchor="ls")
  s.save("score_vs_cost.png")


def failures():
  s = Sheet()
  s.title("Figure 3. Most runs failed on the engineering itself",
          "Primary cause of failure. 4 runs of 1 public dev task, not all 29.")
  rows = [("Engineering wrong or incomplete", 3, RED),
          ("Model service outage, nothing submitted", 1, MUTED)]
  unit = 340  # pixels per run; four runs fit inside the sheet
  for i, (name, count, color) in enumerate(rows):
    y = 250 + i * 210
    s.text(72, y, name, 34, kind="head")
    s.rect(72, y + 62, 72 + count * unit, y + 132, color, color)
    for k in range(1, count):
      s.line((72 + k * unit, y + 62), (72 + k * unit, y + 132), color=PAPER, width=4)
    s.text(72 + count * unit + 28, y + 97, f"{count} of 4", 34, color, "head", "lm")
  s.line((72, 686), (1528, 686), color=RULE, width=1)
  s.text(72, 714, "Unit or arithmetic errors were not isolated as a primary cause in any run.", 26, MUTED)
  s.save("failures.png")


def cover():
  s = Sheet(1120, 560)
  s.text(56, 52, "Show your source", 68, kind="head")
  s.text(56, 142, "A traceable harness for engineering agents,", 28, MUTED)
  s.text(56, 180, "and what traceability did not fix", 28, MUTED)
  # A worked trace: file quote, then ledger value, then calculation.
  steps = [(56, "Quoted from a file", "w = 1.5 kip/ft", "L = 20 ft"),
           (420, "Calculated with units", "M = w * L**2 / 8", "M = 75 kip-ft"),
           (784, "Right answer?", "Not checked", "by the ledger")]
  for i, (x, head, first, second) in enumerate(steps):
    color = RED if i == 2 else BLUE
    s.rect(x, 318, x + 280, 468, color, (255, 255, 255))
    s.text(x, 280, head, 24, color, "head")
    kind = "text" if i == 2 else "mono"
    s.text(x + 24, 352, first, 26, color if i == 2 else INK, kind)
    s.text(x + 24, 402, second, 26, color if i == 2 else INK, kind)
    if i < 2:
      s.arrow((x + 280, 393), (x + 364, 393), color=INK)
  s.text(56, 500, "Illustrative example values", 18, MUTED)
  s.save("cover.png")


if __name__ == "__main__":
  architecture()
  score_vs_cost()
  failures()
  cover()
