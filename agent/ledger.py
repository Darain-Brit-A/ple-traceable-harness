"""Provenance ledger: every value has a source, a formula or a stated basis.

Nothing here calls a model, so all of it is testable offline.
"""

import ast
import keyword
import math
import operator
import re

import pint

UNITS = pint.UnitRegistry()
# US customary units that engineering documents use and pint does not define.
for _definition in (
    "psf = force_pound / foot ** 2",
    "ksf = 1000 * psf",
    "pcf = force_pound / foot ** 3",
    "plf = force_pound / foot",
    "klf = 1000 * plf",
):
  UNITS.define(_definition)

# A "-" right after a word or number is a hyphen, not a minus sign.
NUMBER = re.compile(r"(?:(?<![\w)])-)?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")

# Numbering and dates are labels, not engineering values.
_MONTH = (r"(?:January|February|March|April|May|June|July|August|September|"
          r"October|November|December)")
LABELS = re.compile(
    r"^[ \t]*(?:#+[ \t]*)?\d+(?:\.\d+)*[.)](?=\s)"  # "2." and "3.1)"
    r"|^[ \t]*#+[ \t]*\d+(?:\.\d+)*"                # "### 3.1 Loads"
    rf"|\b{_MONTH}\s+\d{{1,2}}\b(?:,?\s+\d{{4}})?"
    rf"|\b\d{{1,2}}\s+{_MONTH}\b"
    r"|\b\d{4}-\d{2}-\d{2}\b",
    re.M | re.I)

_BINARY = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
}


class LedgerError(ValueError):
  """A value that cannot be recorded or computed, with the reason."""


def parse_number(text):
  return float(text.replace(",", ""))


def _squash(text):
  return " ".join(text.split()).lower()


def _quoted(quote, text):
  """Whether `quote` is in `text` without cutting a number in two."""
  quote, text = _squash(quote), _squash(text)
  start = r"(?<!\d)(?<!\d[.,])" if quote[:1].isdigit() else ""
  end = r"(?![.,]?\d)" if quote[-1:].isdigit() else ""
  return re.search(start + re.escape(quote) + end, text) is not None


def _check_unit(unit):
  """pint evaluates a unit as arithmetic, so "m*9**9**9" would never return."""
  power = r"(?:\*\*|\^)\s*-?[0-9](?:\.[0-9])?"
  rest = re.sub(power + r"(?![0-9.])", "", re.sub(r"^\s*1\s*/", "", unit))
  if (len(unit) > 60 or re.search(r"[0-9]|\*\*|\^", rest)
      or re.search(power + r"\s*(?:\*\*|\^)|\)\s*(?:\*\*|\^)", unit)):
    raise LedgerError(f"unsupported unit {unit[:60]!r}; write it like kip*ft or in**4")


def _magnitude(value):
  return value.to_base_units().magnitude if value.dimensionless else value.magnitude


class Ledger:
  """Named quantities and where each one came from."""

  def __init__(self):
    self.entries = {}

  def _add(self, name, quantity, kind, source):
    # The ledger is exported as Python, so a bad name or value breaks every script.
    if not name.isidentifier() or keyword.iskeyword(name):
      raise LedgerError(f"'{name}' is not a valid name; use letters, digits, _")
    value = quantity.magnitude
    if isinstance(value, complex) or not math.isfinite(value):
      raise LedgerError(f"'{name}' is not a finite real number: {value}")
    self.entries[name] = {"quantity": quantity, "kind": kind, "source": source}
    return f"{name} = {quantity:~P} [{kind}: {source}]"

  def _quantity(self, value, unit):
    _check_unit(unit or "")
    try:
      return UNITS.Quantity(float(value), unit or "dimensionless")
    except Exception as exc:
      raise LedgerError(f"cannot read value {value!r} with unit {unit!r}: {exc}")

  def record_input(self, name, value, unit, path, quote, file_text):
    """Records a value read from a project file.

    The quote must appear in the file and contain the value. Pass
    `file_text=None` for drawings and scans with no text, which are recorded
    as unverified.
    """
    quantity = self._quantity(value, unit)
    numbers = [parse_number(n) for n in NUMBER.findall(quote)]
    if not any(math.isclose(n, float(value), rel_tol=1e-9) for n in numbers):
      raise LedgerError(f"the quote does not contain the value {value}")
    if file_text is None:
      return self._add(name, quantity, "read from image, unverified", path)
    if not _quoted(quote, file_text):
      raise LedgerError(
          f"the quote was not found in {path}; copy it exactly from the file")
    return self._add(name, quantity, "input", f'{path}: "{quote.strip()}"')

  def record_assumption(self, name, value, unit, basis):
    """Records a code value or assumption that no project file states."""
    if not basis or not basis.strip():
      raise LedgerError("state the basis: the code clause or the reason")
    return self._add(
        name, self._quantity(value, unit), "assumption", basis.strip())

  def calculate(self, name, formula, unit):
    """Evaluates `formula` over ledger names, checking dimensions."""
    _check_unit(unit or "")
    try:
      tree = ast.parse(formula, mode="eval")
      result = self._eval(tree.body)
      result = UNITS.Quantity(result) if not hasattr(result, "to") else result
      result = result.to(unit or "dimensionless")
    except LedgerError:
      raise
    except pint.DimensionalityError as exc:
      raise LedgerError(f"unit mismatch in '{formula}': {exc}")
    except Exception as exc:
      raise LedgerError(f"cannot evaluate '{formula}': {type(exc).__name__}: {exc}")
    return self._add(name, result, "calculated", formula)

  def _eval(self, node):
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
      return float(node.value)  # integer powers can grow without limit
    if isinstance(node, ast.Name):
      if node.id == "pi":
        return math.pi
      if node.id in self.entries:
        return self.entries[node.id]["quantity"]
      raise LedgerError(f"'{node.id}' is not in the ledger; record it first")
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
      left, right = self._eval(node.left), self._eval(node.right)
      if isinstance(node.op, ast.Pow):
        if abs(getattr(right, "magnitude", right)) > 20:
          raise LedgerError("exponent is too large")
      return _BINARY[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
      value = self._eval(node.operand)
      return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
      args = [self._eval(a) for a in node.args]
      name = node.func.id
      if name in ("min", "max") and len(args) > 1:
        return (min if name == "min" else max)(args)
      if name == "abs" and len(args) == 1:
        return abs(args[0])
      if name == "sqrt" and len(args) == 1:
        return args[0] ** 0.5
      if name in ("sin", "cos", "tan", "log", "log10", "exp") and len(args) == 1:
        value = args[0]
        if hasattr(value, "to"):
          unit = "radian" if name in ("sin", "cos", "tan") else "dimensionless"
          value = value.to(unit).magnitude
        return getattr(math, name)(value)
    raise LedgerError(f"unsupported expression: {ast.dump(node)[:80]}")

  def has_inputs(self):
    """Whether any value was recorded from a project file."""
    return any(e["kind"] in ("input", "read from image, unverified")
               for e in self.entries.values())

  def export(self):
    """The ledger as a Python module, for scripts in the task container."""
    lines = ["# Written by the harness from the ledger. Do not edit."]
    for name, entry in self.entries.items():
      quantity = entry["quantity"]
      lines.append(f"{name} = {float(quantity.magnitude)!r}"
                   f"  # {quantity.units:~P} [{entry['kind']}]")
    return "\n".join(lines) + "\n"

  def describe(self):
    if not self.entries:
      return "the ledger is empty"
    return "\n".join(
        f"{name} = {e['quantity']:~P} [{e['kind']}: {e['source']}]"
        for name, e in self.entries.items())

  def traces(self, token):
    """Whether a written number matches a ledger value at its precision."""
    written = abs(parse_number(token))
    decimals = len(token.partition(".")[2])
    for entry in self.entries.values():
      value = abs(float(_magnitude(entry["quantity"])))
      raw = abs(float(entry["quantity"].magnitude))
      for candidate in (value, raw):
        if (abs(candidate - written) <= 0.5 * 10 ** -decimals + 1e-9
            or math.isclose(candidate, written, rel_tol=0.005)):
          return True
    return False

  def untraced(self, text, limit=25):
    """Numbers in `text` that match no ledger value, with their context."""
    found, seen = [], set()
    # Blank out labels, keeping positions so the context stays readable.
    text = LABELS.sub(lambda m: " " * len(m.group()), text)
    for match in NUMBER.finditer(text):
      token = match.group()
      start, end = match.span()
      before = text[max(0, start - 16):start]
      # Skip identifiers and references: A36, 12.8-1, ASCE 7-22, Section 4.
      if re.search(r"[A-Za-z_.\-/#§]$", before) or re.match(
          r"[A-Za-z_]|[.\-/]\d", text[end:end + 2]):
        continue
      if re.search(r"(section|sec\.|table|eq\.?|equation|figure|fig\.|page|"
                   r"clause|sheet|rev|asce|aci|aisc|nec|ibc)\s*\(?$",
                   before, re.I):
        continue
      value = abs(parse_number(token))
      if "." not in token and (value <= 12 or 1900 <= value <= 2100):
        continue
      if token in seen or self.traces(token):
        continue
      seen.add(token)
      context = " ".join(text[max(0, start - 40):end + 20].split())
      found.append(f"{token} in '...{context}...'")
      if len(found) >= limit:
        break
    return found
