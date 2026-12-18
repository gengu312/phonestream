from __future__ import annotations

import ast
import json
import math
import re
from typing import Any

_VALID_COORDS = {"pixel", "1000", "999"}
_DIRECTIONS = {"up", "down", "left", "right"}
_FENCE_RE = re.compile(r"^\s*```(?:\w+)?\s*(.*?)\s*```\s*$", re.DOTALL)
_TOOL_CALL_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.DOTALL | re.IGNORECASE)
_ANSWER_RE = re.compile(r"<answer>\s*(.*?)\s*</answer>", re.DOTALL | re.IGNORECASE)
_THINK_CLOSE_RE = re.compile(r"</(?:grounding_)?th(?:inking|ink|in)>", re.IGNORECASE)
_THINK_OPEN_RE = re.compile(r"^\s*<(?:grounding_)?th(?:inking|ink|in)>\s*", re.IGNORECASE)
_ACTION_LINE_RE = re.compile(r"(?:^|\n)\s*Action\s*:\s*(.+)", re.IGNORECASE | re.DOTALL)
_AUTOGLM_CALL_RE = re.compile(r"(?:^|\n)\s*((?:do|finish)\s*\(.*)", re.DOTALL)
_UITARS_CALL_RE = re.compile(r"(?:^|\n)\s*([a-zA-Z_]\w*\s*\(.*)", re.DOTALL)
_BOX_WRAP_RE = re.compile(r"<\|box_(?:start|end)\|>|</?point>", re.IGNORECASE)


def parse(
    raw: str,
    adapter: str,
    image_size: tuple[int, int],
    frame_size: tuple[int, int],
    marks: dict[int, tuple[int, int]] | None = None,
    coordinates: str | None = None,
) -> dict[str, Any]:
    """Parse raw model output into a normalized PhoneStream action dict."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Empty or non-string model output")
    iw, ih = _validate_size(image_size, "image_size")
    fw, fh = _validate_size(frame_size, "frame_size")

    if adapter not in {"autoglm", "qwen_vl", "generic_openai"}:
        raise ValueError(f"Unknown adapter: {adapter!r}")

    mode = (
        coordinates
        if coordinates is not None
        else ("pixel" if adapter == "generic_openai" else "1000")
    )
    if mode not in _VALID_COORDS:
        raise ValueError(f"Unknown coordinates mode: {mode!r}")

    scale = (float(iw), float(ih)) if mode == "pixel" else (float(mode), float(mode))

    if adapter == "autoglm":
        return _parse_autoglm(raw, scale, (fw, fh))
    if adapter == "qwen_vl":
        return _parse_qwen_vl(raw, scale, (fw, fh))
    return _parse_generic_openai(raw, scale, (fw, fh), marks)


def _validate_size(size: tuple[int, int], name: str) -> tuple[int, int]:
    if not isinstance(size, (tuple, list)) or len(size) != 2:
        raise ValueError(f"Invalid {name}: {size!r}")
    w, h = size
    if (
        isinstance(w, bool)
        or isinstance(h, bool)
        or not isinstance(w, int)
        or not isinstance(h, int)
        or w <= 0
        or h <= 0
    ):
        raise ValueError(f"Invalid {name}: {size!r}")
    return w, h


def _to_number(value: Any, label: str = "coordinate") -> float:
    if isinstance(value, bool):
        raise ValueError(f"Invalid {label}: {value!r}")
    if isinstance(value, str):
        stripped = value.strip()
        if not re.fullmatch(r"-?\d+(?:\.\d+)?", stripped):
            raise ValueError(f"Invalid {label}: {value!r}")
        num = float(stripped)
    elif isinstance(value, (int, float)):
        num = float(value)
    else:
        raise ValueError(f"Invalid {label}: {value!r}")
    if not math.isfinite(num):
        raise ValueError(f"Non-finite {label}: {value!r}")
    return num


def _scale_point(
    x: Any,
    y: Any,
    scale: tuple[float, float],
    frame_size: tuple[int, int],
) -> list[int]:
    nx, ny = _to_number(x, "x"), _to_number(y, "y")
    sx, sy = scale
    fw, fh = frame_size
    if nx < 0 or nx > sx or ny < 0 or ny > sy:
        raise ValueError(f"Coordinate out of bounds: ({nx}, {ny}) for scale ({sx}, {sy})")
    px = min(fw - 1, round(nx / sx * fw))
    py = min(fh - 1, round(ny / sy * fh))
    return [px, py]


def _scale_pair(
    pair: Any,
    scale: tuple[float, float],
    frame_size: tuple[int, int],
) -> list[int]:
    if not isinstance(pair, (list, tuple)) or len(pair) != 2:
        raise ValueError(f"Expected 2-element coordinate pair, got: {pair!r}")
    return _scale_point(pair[0], pair[1], scale, frame_size)


def _resolve_mark(
    mark_id: Any,
    marks: dict[int, tuple[int, int]] | None,
    frame_size: tuple[int, int],
) -> list[int]:
    if isinstance(mark_id, bool) or not isinstance(mark_id, int):
        raise ValueError(f"Invalid mark id: {mark_id!r}")
    if marks is None or mark_id not in marks:
        raise ValueError(f"Unknown mark id: {mark_id!r}")
    coord = marks[mark_id]
    if not isinstance(coord, (tuple, list)) or len(coord) != 2:
        raise ValueError(f"Invalid mark coordinate: {coord!r}")
    fx, fy = _to_number(coord[0], "mark.x"), _to_number(coord[1], "mark.y")
    fw, fh = frame_size
    if fx < 0 or fx >= fw or fy < 0 or fy >= fh:
        raise ValueError(f"Mark coordinate out of bounds: ({fx}, {fy}) for frame ({fw}, {fh})")
    return [round(fx), round(fy)]


def _swipe_from_direction(
    direction: str,
    frame_size: tuple[int, int],
    start: list[int] | None = None,
) -> list[int]:
    d = direction.strip().lower()
    if d not in _DIRECTIONS:
        raise ValueError(f"Unknown swipe direction: {direction!r}")
    fw, fh = frame_size
    dx, dy = max(1, round(fw * 0.25)), max(1, round(fh * 0.25))
    if start is None:
        cx, cy = fw // 2, fh // 2
        if d == "up":
            return [cx, min(fh - 1, cy + dy), cx, max(0, cy - dy)]
        if d == "down":
            return [cx, max(0, cy - dy), cx, min(fh - 1, cy + dy)]
        if d == "left":
            return [min(fw - 1, cx + dx), cy, max(0, cx - dx), cy]
        return [max(0, cx - dx), cy, min(fw - 1, cx + dx), cy]
    x, y = start
    if d == "up":
        return [x, y, x, max(0, y - dy)]
    if d == "down":
        return [x, y, x, min(fh - 1, y + dy)]
    if d == "left":
        return [x, y, max(0, x - dx), y]
    return [x, y, min(fw - 1, x + dx), y]


def _strip_fence(text: str) -> str:
    m = _FENCE_RE.match(text.strip())
    return m.group(1).strip() if m else text.strip()


def _ast_literal(node: ast.AST) -> Any:
    """Strictly evaluate AST literals without executing any code."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        val = _ast_literal(node.operand)
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ValueError("Invalid unary operand in call")
        return +val if isinstance(node.op, ast.UAdd) else -val
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_ast_literal(elt) for elt in node.elts]
    if isinstance(node, ast.Dict):
        return {
            _ast_literal(k): _ast_literal(v) for k, v in zip(node.keys, node.values, strict=True)
        }
    raise ValueError(f"Unsupported expression node: {type(node).__name__}")


def _parse_call(expr: str) -> tuple[str, list[Any], dict[str, Any]]:
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"Invalid call syntax: {expr!r}") from exc
    call = tree.body
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
        raise ValueError(f"Expected function call, got: {expr!r}")
    args = [_ast_literal(a) for a in call.args]
    kwargs: dict[str, Any] = {}
    for kw in call.keywords:
        if kw.arg is None:
            raise ValueError("Star kwargs are not allowed")
        kwargs[kw.arg] = _ast_literal(kw.value)
    return call.func.id, args, kwargs


def _require_str(value: Any, field: str, non_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError(f"Field {field!r} must be a string")
    if non_empty and not value.strip():
        raise ValueError(f"Field {field!r} must not be empty")
    return value


# ---------------------------------------------------------------------------
# AutoGLM adapter
# ---------------------------------------------------------------------------


def _extract_autoglm_expr(raw: str) -> str:
    if m := re.search(r"<answer>\s*(.*?)(?:</answer>|$)", raw, re.I | re.S):
        body = _strip_fence(m.group(1))
    elif _THINK_CLOSE_RE.search(raw):
        body = _strip_fence(_THINK_CLOSE_RE.split(raw)[-1])
    else:
        body = _strip_fence(_THINK_OPEN_RE.sub("", raw))
    if not body:
        raise ValueError("Empty AutoGLM action body")
    # oMLX can drop the closing answer token and emit literal newlines in finish.
    if body.startswith("finish("):
        body = body.replace("\r\n", "\n").replace("\n", r"\n")
    if re.match(r"^(?:do|finish)\s*\(", body):
        return body
    if m := _AUTOGLM_CALL_RE.search(body):
        return m.group(1).strip()
    raise ValueError(f"Unrecognized AutoGLM output: {raw!r}")


_AUTOGLM_FINISH_FALLBACK_RE = re.compile(
    r'^\s*finish\s*\(\s*(?:message\s*=\s*)?(["\'])(.*)\1\s*\)\s*$',
    re.DOTALL,
)
_AUTOGLM_TYPE_FALLBACK_RE = re.compile(
    r'^\s*do\s*\(\s*action\s*=\s*(["\'])(?:Type|Type_Name)\1\s*,\s*text\s*=\s*(["\'])(.*)\2\s*\)\s*$',
    re.DOTALL | re.IGNORECASE,
)


def _parse_autoglm_fallback(expr: str) -> dict[str, Any] | None:
    if m := _AUTOGLM_FINISH_FALLBACK_RE.match(expr):
        return {"kind": "finish", "text": m.group(2)}
    if m := _AUTOGLM_TYPE_FALLBACK_RE.match(expr):
        return {"kind": "type", "text": m.group(3)}
    return None


def _parse_autoglm(
    raw: str,
    scale: tuple[float, float],
    frame_size: tuple[int, int],
) -> dict[str, Any]:
    expr = _extract_autoglm_expr(raw)
    try:
        func, args, kw = _parse_call(expr)
    except ValueError:
        if fallback := _parse_autoglm_fallback(expr):
            return fallback
        escaped = (
            expr.replace("\r\n", "\n")
            .replace("\n", r"\n")
            .replace("\r", r"\r")
            .replace("\t", r"\t")
        )
        if escaped != expr:
            func, args, kw = _parse_call(escaped)
        else:
            raise

    if func == "finish":
        if args and "message" not in kw:
            msg = _require_str(args[0], "message")
        elif "message" in kw:
            msg = _require_str(kw["message"], "message")
        else:
            msg = ""
        return {"kind": "finish", "text": msg}

    if func != "do" or args:
        raise ValueError(f"Unsupported AutoGLM call: {func!r}")

    action = _require_str(kw.get("action"), "action", non_empty=True).strip().lower()

    if action == "tap":
        pts = _scale_pair(kw.get("element"), scale, frame_size)
        res: dict[str, Any] = {"kind": "tap", "points": pts}
        if "message" in kw and kw["message"] is not None:
            res["text"] = _require_str(kw["message"], "message")
        return res
    if action in {"long press", "long_press"}:
        pts = _scale_pair(kw.get("element"), scale, frame_size)
        return {"kind": "tap", "points": pts, "data": {"gesture": "long_press"}}
    if action in {"double tap", "double_tap"}:
        pts = _scale_pair(kw.get("element"), scale, frame_size)
        return {"kind": "tap", "points": pts, "data": {"gesture": "double_tap"}}
    if action == "swipe":
        p1 = _scale_pair(kw.get("start"), scale, frame_size)
        p2 = _scale_pair(kw.get("end"), scale, frame_size)
        return {"kind": "swipe", "points": p1 + p2}
    if action in {"type", "type_name"}:
        text = _require_str(kw.get("text"), "text")
        return {"kind": "type", "text": text}
    if action == "launch":
        app = _require_str(kw.get("app"), "app", non_empty=True)
        return {"kind": "launch", "text": app}
    if action == "back":
        return {"kind": "back"}
    if action == "home":
        return {"kind": "home"}
    if action == "wait":
        res = {"kind": "wait"}
        if "duration" in kw and kw["duration"] is not None:
            res["data"] = {"duration": kw["duration"]}
        return res
    if action in {"take_over", "takeover", "interact"}:
        res = {"kind": "takeover"}
        if "message" in kw and kw["message"] is not None:
            res["text"] = _require_str(kw["message"], "message")
        return res

    raise ValueError(f"Unknown AutoGLM action: {kw.get('action')!r}")


# ---------------------------------------------------------------------------
# Qwen-VL adapter (MAI-UI, GELab-Zero, UI-TARS)
# ---------------------------------------------------------------------------


def _parse_qwen_vl(
    raw: str,
    scale: tuple[float, float],
    frame_size: tuple[int, int],
) -> dict[str, Any]:
    # 1. MAI-UI <tool_call>...</tool_call> or <answer>{...}</answer> or direct mobile_use JSON
    if m := _TOOL_CALL_RE.search(raw):
        return _parse_mai_ui_json(m.group(1), scale, frame_size)
    if m := _ANSWER_RE.search(raw):
        return _parse_mai_ui_answer(m.group(1), scale, frame_size)

    stripped = _strip_fence(_THINK_CLOSE_RE.split(raw)[-1] if _THINK_CLOSE_RE.search(raw) else raw)
    stripped = _THINK_OPEN_RE.sub("", stripped).strip()

    if stripped.startswith("{") and stripped.endswith("}"):
        return _parse_mai_ui_json(stripped, scale, frame_size)

    # 2. GELab-Zero tab-separated key:value format
    if "\t" in stripped or re.search(r"(?:^|\s)action\s*:\s*[A-Z_]+", stripped):
        return _parse_gelab(stripped, scale, frame_size)

    # 3. UI-TARS Thought / Action: func(...)
    return _parse_uitars(raw, scale, frame_size)


def _parse_mai_ui_answer(
    payload: str,
    scale: tuple[float, float],
    frame_size: tuple[int, int],
) -> dict[str, Any]:
    try:
        obj = json.loads(_strip_fence(payload))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid MAI-UI answer JSON: {payload!r}") from exc
    if not isinstance(obj, dict) or "coordinate" not in obj:
        raise ValueError(f"Invalid MAI-UI answer payload: {obj!r}")
    return {"kind": "tap", "points": _scale_pair(obj["coordinate"], scale, frame_size)}


def _parse_mai_ui_json(
    payload: str,
    scale: tuple[float, float],
    frame_size: tuple[int, int],
) -> dict[str, Any]:
    try:
        obj = json.loads(_strip_fence(payload))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid MAI-UI tool_call JSON: {payload!r}") from exc
    if not isinstance(obj, dict):
        raise ValueError("MAI-UI tool_call must be a JSON object")
    if "name" in obj and obj["name"] != "mobile_use":
        raise ValueError(f"Unsupported MAI-UI tool name: {obj['name']!r}")
    args = obj.get("arguments")
    if not isinstance(args, dict):
        raise ValueError("MAI-UI tool_call missing 'arguments' object")

    action = _require_str(args.get("action"), "action", non_empty=True).strip().lower()

    if action == "click":
        return {"kind": "tap", "points": _scale_pair(args.get("coordinate"), scale, frame_size)}
    if action == "long_press":
        return {
            "kind": "tap",
            "points": _scale_pair(args.get("coordinate"), scale, frame_size),
            "data": {"gesture": "long_press"},
        }
    if action == "double_click":
        return {
            "kind": "tap",
            "points": _scale_pair(args.get("coordinate"), scale, frame_size),
            "data": {"gesture": "double_tap"},
        }
    if action == "type":
        text = _require_str(args.get("text"), "text")
        res: dict[str, Any] = {"kind": "type", "text": text}
        if "coordinate" in args and args["coordinate"] is not None:
            res["points"] = _scale_pair(args["coordinate"], scale, frame_size)
        return res
    if action == "drag":
        p1 = _scale_pair(args.get("start_coordinate"), scale, frame_size)
        p2 = _scale_pair(args.get("end_coordinate"), scale, frame_size)
        return {"kind": "swipe", "points": p1 + p2}
    if action == "swipe":
        if "start_coordinate" in args and "end_coordinate" in args:
            p1 = _scale_pair(args["start_coordinate"], scale, frame_size)
            p2 = _scale_pair(args["end_coordinate"], scale, frame_size)
            return {"kind": "swipe", "points": p1 + p2}
        direction = _require_str(args.get("direction"), "direction", non_empty=True)
        start = (
            _scale_pair(args["coordinate"], scale, frame_size)
            if args.get("coordinate") is not None
            else None
        )
        return {"kind": "swipe", "points": _swipe_from_direction(direction, frame_size, start)}
    if action == "open":
        app = _require_str(args.get("text", args.get("app")), "text", non_empty=True)
        return {"kind": "launch", "text": app}
    if action == "system_button":
        btn = _require_str(args.get("button"), "button", non_empty=True).strip().lower()
        if btn == "back":
            return {"kind": "back"}
        if btn == "home":
            return {"kind": "home"}
        raise ValueError(f"Unsupported system_button: {btn!r}")
    if action == "wait":
        return {"kind": "wait"}
    if action == "terminate":
        status = _require_str(args.get("status", "success"), "status")
        text = _require_str(args.get("text", status), "text")
        return {"kind": "finish", "text": text, "data": {"status": status}}
    if action == "answer":
        return {"kind": "finish", "text": _require_str(args.get("text", ""), "text")}
    if action == "ask_user":
        return {"kind": "takeover", "text": _require_str(args.get("text", ""), "text")}

    raise ValueError(f"Unknown MAI-UI action: {args.get('action')!r}")


def _parse_gelab_point(
    raw_pt: str,
    scale: tuple[float, float],
    frame_size: tuple[int, int],
) -> list[int]:
    cleaned = raw_pt.strip().strip("[]()")
    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    if len(parts) != 2:
        raise ValueError(f"Invalid GELab point: {raw_pt!r}")
    try:
        x, y = float(parts[0]), float(parts[1])
    except ValueError as exc:
        raise ValueError(f"Invalid GELab point numbers: {raw_pt!r}") from exc
    return _scale_point(x, y, scale, frame_size)


def _parse_gelab(
    body: str,
    scale: tuple[float, float],
    frame_size: tuple[int, int],
) -> dict[str, Any]:
    target_line = None
    for line in body.splitlines():
        if re.search(r"(?:^|\t)action\s*:", line, re.IGNORECASE):
            target_line = line
            break
    if target_line is None:
        raise ValueError(f"Missing GELab action field: {body!r}")

    fields: dict[str, str] = {}
    for seg in target_line.split("\t"):
        seg = seg.strip()
        if not seg:
            continue
        if ":" not in seg:
            raise ValueError(f"Malformed GELab segment: {seg!r}")
        k, v = seg.split(":", 1)
        fields[k.strip().lower()] = v.strip()

    action = fields.get("action", "").upper()
    if not action:
        raise ValueError("Empty GELab action")

    if action == "CLICK":
        if "point" not in fields:
            raise ValueError("GELab CLICK missing point")
        return {"kind": "tap", "points": _parse_gelab_point(fields["point"], scale, frame_size)}
    if action == "LONGPRESS":
        if "point" not in fields:
            raise ValueError("GELab LONGPRESS missing point")
        return {
            "kind": "tap",
            "points": _parse_gelab_point(fields["point"], scale, frame_size),
            "data": {"gesture": "long_press"},
        }
    if action == "TYPE":
        if "value" not in fields:
            raise ValueError("GELab TYPE missing value")
        res: dict[str, Any] = {"kind": "type", "text": fields["value"]}
        if "point" in fields and fields["point"]:
            res["points"] = _parse_gelab_point(fields["point"], scale, frame_size)
        return res
    if action == "SLIDE":
        if "point1" not in fields or "point2" not in fields:
            raise ValueError("GELab SLIDE missing point1/point2")
        p1 = _parse_gelab_point(fields["point1"], scale, frame_size)
        p2 = _parse_gelab_point(fields["point2"], scale, frame_size)
        return {"kind": "swipe", "points": p1 + p2}
    if action == "AWAKE":
        app = _require_str(fields.get("value"), "value", non_empty=True)
        return {"kind": "launch", "text": app}
    if action == "WAIT":
        res = {"kind": "wait"}
        if "value" in fields and fields["value"]:
            try:
                res["data"] = {"seconds": float(fields["value"])}
            except ValueError:
                res["data"] = {"duration": fields["value"]}
        return res
    if action == "INFO":
        return {"kind": "takeover", "text": fields.get("value", "")}
    if action == "COMPLETE":
        text = fields.get("return", fields.get("value", fields.get("summary", "")))
        return {"kind": "finish", "text": text}
    if action == "ABORT":
        return {"kind": "finish", "text": fields.get("value", ""), "data": {"status": "abort"}}
    if action == "BACK":
        return {"kind": "back"}
    if action == "HOME":
        return {"kind": "home"}

    raise ValueError(f"Unknown GELab action: {action!r}")


def _parse_uitars_box(
    box: Any,
    scale: tuple[float, float],
    frame_size: tuple[int, int],
) -> list[int]:
    if not isinstance(box, str):
        raise ValueError(f"UI-TARS box must be string, got: {box!r}")
    cleaned = _BOX_WRAP_RE.sub("", box).strip().strip("()[]")
    parts = [p for p in re.split(r"[\s,]+", cleaned) if p]
    if len(parts) not in {2, 4}:
        raise ValueError(f"Invalid UI-TARS box: {box!r}")
    try:
        nums = [float(p) for p in parts]
    except ValueError as exc:
        raise ValueError(f"Invalid UI-TARS box numbers: {box!r}") from exc
    if len(nums) == 2:
        return _scale_point(nums[0], nums[1], scale, frame_size)
    # Validate both corners before taking center
    _scale_point(nums[0], nums[1], scale, frame_size)
    _scale_point(nums[2], nums[3], scale, frame_size)
    return _scale_point((nums[0] + nums[2]) / 2, (nums[1] + nums[3]) / 2, scale, frame_size)


def _parse_uitars(
    raw: str,
    scale: tuple[float, float],
    frame_size: tuple[int, int],
) -> dict[str, Any]:
    if m := _ACTION_LINE_RE.search(raw):
        expr = _strip_fence(m.group(1))
    else:
        body = _strip_fence(raw)
        if m := _UITARS_CALL_RE.search(body):
            expr = m.group(1).strip()
        else:
            raise ValueError(f"Unrecognized qwen_vl output: {raw!r}")

    func, args, kw = _parse_call(expr)
    if args:
        raise ValueError(f"Unexpected positional arguments in UI-TARS call: {expr!r}")
    name = func.lower()

    if name == "click":
        box = kw.get("start_box", kw.get("point"))
        return {"kind": "tap", "points": _parse_uitars_box(box, scale, frame_size)}
    if name in {"left_double", "double_click"}:
        box = kw.get("start_box", kw.get("point"))
        return {
            "kind": "tap",
            "points": _parse_uitars_box(box, scale, frame_size),
            "data": {"gesture": "double_tap"},
        }
    if name == "long_press":
        box = kw.get("start_box", kw.get("point"))
        return {
            "kind": "tap",
            "points": _parse_uitars_box(box, scale, frame_size),
            "data": {"gesture": "long_press"},
        }
    if name == "type":
        text = _require_str(kw.get("content", kw.get("text")), "content")
        return {"kind": "type", "text": text}
    if name == "drag":
        p1 = _parse_uitars_box(kw.get("start_box"), scale, frame_size)
        p2 = _parse_uitars_box(kw.get("end_box"), scale, frame_size)
        return {"kind": "swipe", "points": p1 + p2}
    if name == "scroll":
        direction = _require_str(kw.get("direction"), "direction", non_empty=True)
        start = (
            _parse_uitars_box(kw["start_box"], scale, frame_size)
            if kw.get("start_box") is not None
            else None
        )
        return {"kind": "swipe", "points": _swipe_from_direction(direction, frame_size, start)}
    if name == "open_app":
        app = _require_str(kw.get("app_name", kw.get("app")), "app_name", non_empty=True)
        return {"kind": "launch", "text": app}
    if name == "press_home":
        return {"kind": "home"}
    if name == "press_back":
        return {"kind": "back"}
    if name == "wait":
        return {"kind": "wait"}
    if name == "finished":
        text = _require_str(kw.get("content", ""), "content")
        return {"kind": "finish", "text": text}
    if name == "call_user":
        res: dict[str, Any] = {"kind": "takeover"}
        if "content" in kw and kw["content"] is not None:
            res["text"] = _require_str(kw["content"], "content")
        return res

    raise ValueError(f"Unknown UI-TARS action: {func!r}")


# ---------------------------------------------------------------------------
# Generic OpenAI JSON adapter
# ---------------------------------------------------------------------------


def _resolve_generic_point(
    obj: Any,
    scale: tuple[float, float],
    frame_size: tuple[int, int],
    marks: dict[int, tuple[int, int]] | None,
) -> list[int]:
    if isinstance(obj, (list, tuple)):
        return _scale_pair(obj, scale, frame_size)
    if isinstance(obj, dict):
        if "mark" in obj and obj["mark"] is not None:
            return _resolve_mark(obj["mark"], marks, frame_size)
        if "x" in obj and "y" in obj:
            return _scale_point(obj["x"], obj["y"], scale, frame_size)
    raise ValueError(f"Invalid point specification: {obj!r}")


def _parse_generic_openai(
    raw: str,
    scale: tuple[float, float],
    frame_size: tuple[int, int],
    marks: dict[int, tuple[int, int]] | None,
) -> dict[str, Any]:
    body = _strip_fence(raw)
    try:
        obj = json.loads(body)
    except json.JSONDecodeError:
        # Some gateways emit Python-style dicts. Never recover executable actions.
        if not body.startswith("{") or len(body) > 16384:
            raise ValueError("Invalid generic_openai JSON") from None
        try:
            obj = _ast_literal(ast.parse(body, mode="eval").body)
            json.dumps(obj, allow_nan=False)
        except (SyntaxError, ValueError, TypeError, RecursionError) as exc:
            raise ValueError("Invalid finish literal") from exc
        if not isinstance(obj, dict) or obj.get("action") != "finish":
            raise ValueError("Only finish can use non-JSON literals")
    if not isinstance(obj, dict):
        raise ValueError("generic_openai output must be a JSON object")

    action = _require_str(obj.get("action"), "action", non_empty=True).strip().lower()
    res: dict[str, Any] = {}

    if action == "tap":
        res["kind"] = "tap"
        res["points"] = _resolve_generic_point(obj, scale, frame_size, marks)
    elif action == "swipe":
        if "start" not in obj or "end" not in obj:
            raise ValueError("generic_openai swipe requires 'start' and 'end'")
        p1 = _resolve_generic_point(obj["start"], scale, frame_size, marks)
        p2 = _resolve_generic_point(obj["end"], scale, frame_size, marks)
        res["kind"] = "swipe"
        res["points"] = p1 + p2
    elif action == "type":
        res["kind"] = "type"
        res["text"] = _require_str(obj.get("text"), "text")
        if ("mark" in obj and obj["mark"] is not None) or ("x" in obj and "y" in obj):
            res["points"] = _resolve_generic_point(obj, scale, frame_size, marks)
    elif action == "back":
        res["kind"] = "back"
    elif action == "home":
        res["kind"] = "home"
    elif action == "wait":
        res["kind"] = "wait"
    elif action == "launch":
        app = _require_str(obj.get("text", obj.get("app")), "text", non_empty=True)
        res["kind"] = "launch"
        res["text"] = app
    elif action == "finish":
        res["kind"] = "finish"
        for field in ("text", "answer", "brief"):
            if obj.get(field) is not None:
                text = _require_str(obj[field], field).strip()
                if text:
                    res["text"] = text
                    break
        if "text" not in res and not obj.get("data"):
            raise ValueError("Empty finish result")
    elif action == "takeover":
        res["kind"] = "takeover"
        if "text" in obj and obj["text"] is not None:
            res["text"] = _require_str(obj["text"], "text")
    else:
        raise ValueError(f"Unknown generic_openai action: {obj.get('action')!r}")

    if "uncertain" in obj:
        if not isinstance(obj["uncertain"], bool):
            raise ValueError("Field 'uncertain' must be a boolean")
        res["uncertain"] = obj["uncertain"]

    if "data" in obj and obj["data"] is not None:
        if not isinstance(obj["data"], dict):
            raise ValueError("Field 'data' must be a dict")
        res["data"] = obj["data"]

    return res
