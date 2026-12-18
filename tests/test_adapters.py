import pytest

from phonestream.models.adapters import parse

IMG = (540, 1200)
FRAME = (1080, 2400)


# ---------------------------------------------------------------------------
# AutoGLM
# ---------------------------------------------------------------------------


def test_autoglm_tap_with_think_and_answer():
    raw = '<think>点击搜索框</think><answer>do(action="Tap", element=[500, 300])</answer>'
    assert parse(raw, "autoglm", IMG, FRAME) == {"kind": "tap", "points": [540, 720]}


def test_autoglm_tap_unclosed_think():
    raw = '<think>do(action="Tap", element=[250, 500])'
    assert parse(raw, "autoglm", IMG, FRAME) == {"kind": "tap", "points": [270, 1200]}


def test_autoglm_actions():
    assert parse('do(action="Swipe", start=[500, 800], end=[500, 200])', "autoglm", IMG, FRAME) == {
        "kind": "swipe",
        "points": [540, 1920, 540, 480],
    }
    assert parse('do(action="Type", text="hello world")', "autoglm", IMG, FRAME) == {
        "kind": "type",
        "text": "hello world",
    }
    assert parse('do(action="Launch", app="微信")', "autoglm", IMG, FRAME) == {
        "kind": "launch",
        "text": "微信",
    }
    assert parse('do(action="Back")', "autoglm", IMG, FRAME) == {"kind": "back"}
    assert parse('do(action="Home")', "autoglm", IMG, FRAME) == {"kind": "home"}
    assert parse('do(action="Wait", duration="2 seconds")', "autoglm", IMG, FRAME) == {
        "kind": "wait",
        "data": {"duration": "2 seconds"},
    }
    assert parse('do(action="Take_over", message="请完成验证码")', "autoglm", IMG, FRAME) == {
        "kind": "takeover",
        "text": "请完成验证码",
    }
    assert parse('do(action="Long Press", element=[100, 200])', "autoglm", IMG, FRAME) == {
        "kind": "tap",
        "points": [108, 480],
        "data": {"gesture": "long_press"},
    }
    assert parse('do(action="Double Tap", element=[100, 200])', "autoglm", IMG, FRAME) == {
        "kind": "tap",
        "points": [108, 480],
        "data": {"gesture": "double_tap"},
    }
    assert parse('<think>done</think>finish(message="已完成下单")', "autoglm", IMG, FRAME) == {
        "kind": "finish",
        "text": "已完成下单",
    }


def test_autoglm_unescaped_quotes_and_newlines_in_text_fields():
    raw_finish = (
        '<answer>finish(message="任务已完成！我已经打开系统设置并查看了蓝牙状态。'
        '根据当前显示，**蓝牙已开启**（显示"已开启"状态）。")'
    )
    assert parse(raw_finish, "autoglm", IMG, FRAME) == {
        "kind": "finish",
        "text": '任务已完成！我已经打开系统设置并查看了蓝牙状态。根据当前显示，**蓝牙已开启**（显示"已开启"状态）。',
    }
    raw_type = '<answer>do(action="Type", text="搜索"保温杯"\n第二行")</answer>'
    assert parse(raw_type, "autoglm", IMG, FRAME) == {
        "kind": "type",
        "text": '搜索"保温杯"\n第二行',
    }


def test_autoglm_rejects_code_injection_and_oob():
    executed = []

    def boom():
        executed.append(True)
        return 100

    with pytest.raises(ValueError):
        parse('do(action="Tap", element=[__import__("os").getpid(), 100])', "autoglm", IMG, FRAME)
    with pytest.raises(ValueError):
        parse('do(action="Tap", element=[100, 100]); 1/0', "autoglm", IMG, FRAME)
    with pytest.raises(ValueError):
        parse('do(action="Tap", element=[-1, 500])', "autoglm", IMG, FRAME)
    with pytest.raises(ValueError):
        parse('do(action="Tap", element=[1001, 500])', "autoglm", IMG, FRAME)
    with pytest.raises(ValueError):
        parse('do(action="Fly", element=[100, 100])', "autoglm", IMG, FRAME)
    assert not executed


# ---------------------------------------------------------------------------
# Qwen-VL: MAI-UI / GELab-Zero / UI-TARS
# ---------------------------------------------------------------------------


def test_qwen_vl_mai_ui_tool_call_and_999_coords():
    raw = (
        "<thinking>点击搜索框</thinking>\n"
        '<tool_call>{"name": "mobile_use", "arguments": '
        '{"action": "click", "coordinate": [500, 300]}}</tool_call>'
    )
    # Default coordinates for qwen_vl is 1000
    assert parse(raw, "qwen_vl", IMG, FRAME) == {"kind": "tap", "points": [540, 720]}
    # Explicit 999 scale matches MAI-UI official formula: round(500/999*1080)=541, round(300/999*2400)=721
    assert parse(raw, "qwen_vl", IMG, FRAME, coordinates="999") == {
        "kind": "tap",
        "points": [541, 721],
    }


def test_qwen_vl_mai_ui_actions():
    def wrap(args_json: str) -> str:
        return f'<tool_call>{{"name": "mobile_use", "arguments": {args_json}}}</tool_call>'

    assert parse(
        wrap('{"action": "drag", "start_coordinate": [500, 800], "end_coordinate": [500, 200]}'),
        "qwen_vl",
        IMG,
        FRAME,
    ) == {"kind": "swipe", "points": [540, 1920, 540, 480]}

    swipe_res = parse(wrap('{"action": "swipe", "direction": "up"}'), "qwen_vl", IMG, FRAME)
    assert swipe_res["kind"] == "swipe"
    x1, y1, x2, y2 = swipe_res["points"]
    assert x1 == x2 and y1 > y2

    assert parse(wrap('{"action": "type", "text": "咖啡"}'), "qwen_vl", IMG, FRAME) == {
        "kind": "type",
        "text": "咖啡",
    }
    assert parse(wrap('{"action": "open", "text": "Settings"}'), "qwen_vl", IMG, FRAME) == {
        "kind": "launch",
        "text": "Settings",
    }
    assert parse(wrap('{"action": "system_button", "button": "Back"}'), "qwen_vl", IMG, FRAME) == {
        "kind": "back"
    }
    assert parse(wrap('{"action": "system_button", "button": "Home"}'), "qwen_vl", IMG, FRAME) == {
        "kind": "home"
    }
    assert parse(wrap('{"action": "wait"}'), "qwen_vl", IMG, FRAME) == {"kind": "wait"}
    assert parse(wrap('{"action": "terminate", "status": "success"}'), "qwen_vl", IMG, FRAME) == {
        "kind": "finish",
        "text": "success",
        "data": {"status": "success"},
    }
    assert parse(wrap('{"action": "answer", "text": "价格为 28 元"}'), "qwen_vl", IMG, FRAME) == {
        "kind": "finish",
        "text": "价格为 28 元",
    }
    assert parse(wrap('{"action": "ask_user", "text": "请确认地址"}'), "qwen_vl", IMG, FRAME) == {
        "kind": "takeover",
        "text": "请确认地址",
    }
    # Grounding <answer>
    grounding = '<grounding_think>按钮</grounding_think><answer>{"coordinate": [500, 500]}</answer>'
    assert parse(grounding, "qwen_vl", IMG, FRAME) == {"kind": "tap", "points": [540, 1200]}


def test_qwen_vl_gelab_tab():
    raw = (
        "<THINK>观察到查询按钮</THINK>\n"
        "explain:点击查询\taction:CLICK\tpoint:400,347\tsummary:执行查询"
    )
    assert parse(raw, "qwen_vl", (576, 1188), (1152, 2376)) == {
        "kind": "tap",
        "points": [461, 824],
    }

    # Quantization quirk <THIN>
    thin_raw = "<THIN>滑动</THINK>\naction:SLIDE\tpoint1:500,800\tpoint2:500,200"
    assert parse(thin_raw, "qwen_vl", IMG, FRAME) == {
        "kind": "swipe",
        "points": [540, 1920, 540, 480],
    }

    assert parse(
        "action:TYPE\tvalue:https://example.com\tpoint:500,100", "qwen_vl", IMG, FRAME
    ) == {"kind": "type", "text": "https://example.com", "points": [540, 240]}
    assert parse("action:AWAKE\tvalue:高德地图", "qwen_vl", IMG, FRAME) == {
        "kind": "launch",
        "text": "高德地图",
    }
    assert parse("action:WAIT\tvalue:3", "qwen_vl", IMG, FRAME) == {
        "kind": "wait",
        "data": {"seconds": 3.0},
    }
    assert parse("action:INFO\tvalue:需要密码", "qwen_vl", IMG, FRAME) == {
        "kind": "takeover",
        "text": "需要密码",
    }
    assert parse("action:COMPLETE\treturn:已查到结果", "qwen_vl", IMG, FRAME) == {
        "kind": "finish",
        "text": "已查到结果",
    }
    assert parse("action:ABORT\tvalue:页面报错", "qwen_vl", IMG, FRAME) == {
        "kind": "finish",
        "text": "页面报错",
        "data": {"status": "abort"},
    }


def test_qwen_vl_uitars():
    raw = "Thought: Click the search button.\nAction: click(start_box='(100,200)')"
    assert parse(raw, "qwen_vl", IMG, FRAME) == {"kind": "tap", "points": [108, 480]}

    # Box wrapper + 4-coord bounding box center
    raw_box = "Action: click(start_box='<|box_start|>(100,200,300,400)<|box_end|>')"
    assert parse(raw_box, "qwen_vl", IMG, FRAME) == {"kind": "tap", "points": [216, 720]}

    # UI-TARS 1.5 pixel mode
    raw_px = "Action: click(start_box='(270,600)')"
    assert parse(raw_px, "qwen_vl", IMG, FRAME, coordinates="pixel") == {
        "kind": "tap",
        "points": [540, 1200],
    }

    assert parse(
        "Action: drag(start_box='(500,800)', end_box='(500,200)')", "qwen_vl", IMG, FRAME
    ) == {"kind": "swipe", "points": [540, 1920, 540, 480]}
    assert parse("Action: type(content='hello')", "qwen_vl", IMG, FRAME) == {
        "kind": "type",
        "text": "hello",
    }
    assert parse("Action: open_app(app_name='Chrome')", "qwen_vl", IMG, FRAME) == {
        "kind": "launch",
        "text": "Chrome",
    }
    assert parse("Action: press_home()", "qwen_vl", IMG, FRAME) == {"kind": "home"}
    assert parse("Action: press_back()", "qwen_vl", IMG, FRAME) == {"kind": "back"}
    assert parse("Action: wait()", "qwen_vl", IMG, FRAME) == {"kind": "wait"}
    assert parse("Action: finished(content='Done!')", "qwen_vl", IMG, FRAME) == {
        "kind": "finish",
        "text": "Done!",
    }
    scroll_res = parse(
        "Action: scroll(start_box='(500,500)', direction='down')", "qwen_vl", IMG, FRAME
    )
    assert scroll_res["kind"] == "swipe"
    assert scroll_res["points"][0] == 540 and scroll_res["points"][3] > scroll_res["points"][1]


def test_qwen_vl_errors():
    with pytest.raises(ValueError):
        parse(
            '<tool_call>{"name": "mobile_use", "arguments": {"action": "click", "coordinate": [1000, 100]}}</tool_call>',
            "qwen_vl",
            IMG,
            FRAME,
            coordinates="999",
        )
    with pytest.raises(ValueError):
        parse(
            '<tool_call>{"name": "other_tool", "arguments": {"action": "click"}}</tool_call>',
            "qwen_vl",
            IMG,
            FRAME,
        )
    with pytest.raises(ValueError):
        parse("action:UNKNOWN\tpoint:100,100", "qwen_vl", IMG, FRAME)
    with pytest.raises(ValueError):
        parse("Action: click(start_box='(-10, 50)')", "qwen_vl", IMG, FRAME)
    with pytest.raises(ValueError):
        parse("Action: eval('1+1')", "qwen_vl", IMG, FRAME)


# ---------------------------------------------------------------------------
# Generic OpenAI JSON
# ---------------------------------------------------------------------------


def test_generic_openai_pixel_and_marks():
    # Default coordinates for generic_openai is pixel (image_size -> frame_size)
    raw = '{"action": "tap", "x": 270, "y": 600}'
    assert parse(raw, "generic_openai", IMG, FRAME) == {"kind": "tap", "points": [540, 1200]}

    # Markdown code fence + mark (marks are already in frame coordinates!)
    fenced = '```json\n{"action": "tap", "mark": 1, "uncertain": true}\n```'
    assert parse(fenced, "generic_openai", IMG, FRAME, marks={1: (900, 1800)}) == {
        "kind": "tap",
        "points": [900, 1800],
        "uncertain": True,
    }

    # Override coordinates to 1000 (including string-encoded numeric coordinates)
    assert parse(
        '{"action": "tap", "x": 500, "y": 500}', "generic_openai", IMG, FRAME, coordinates="1000"
    ) == {"kind": "tap", "points": [540, 1200]}
    assert parse(
        '{"action": "tap", "x": "500", "y": "500"}',
        "generic_openai",
        IMG,
        FRAME,
        coordinates="1000",
    ) == {"kind": "tap", "points": [540, 1200]}


def test_generic_openai_actions():
    assert parse(
        '{"action": "swipe", "start": [270, 900], "end": [270, 300]}',
        "generic_openai",
        IMG,
        FRAME,
    ) == {"kind": "swipe", "points": [540, 1800, 540, 600]}

    assert parse(
        '{"action": "swipe", "start": {"mark": 1}, "end": {"mark": 2}}',
        "generic_openai",
        IMG,
        FRAME,
        marks={1: (500, 2000), 2: (500, 400)},
    ) == {"kind": "swipe", "points": [500, 2000, 500, 400]}

    assert parse(
        '{"action": "type", "text": "上海天气", "mark": 3}',
        "generic_openai",
        IMG,
        FRAME,
        marks={3: (300, 200)},
    ) == {"kind": "type", "text": "上海天气", "points": [300, 200]}

    assert parse(
        '{"action": "finish", "text": "已找到订单", "data": {"order_id": "A123"}, "uncertain": false}',
        "generic_openai",
        IMG,
        FRAME,
    ) == {
        "kind": "finish",
        "text": "已找到订单",
        "data": {"order_id": "A123"},
        "uncertain": False,
    }

    assert parse('{"action": "launch", "text": "淘宝"}', "generic_openai", IMG, FRAME) == {
        "kind": "launch",
        "text": "淘宝",
    }
    assert parse('{"action": "back"}', "generic_openai", IMG, FRAME) == {"kind": "back"}
    assert parse('{"action": "home"}', "generic_openai", IMG, FRAME) == {"kind": "home"}
    assert parse('{"action": "wait"}', "generic_openai", IMG, FRAME) == {"kind": "wait"}
    assert parse('{"action": "takeover", "text": "需人工支付"}', "generic_openai", IMG, FRAME) == {
        "kind": "takeover",
        "text": "需人工支付",
    }


def test_generic_openai_errors():
    # Out-of-bounds pixel
    with pytest.raises(ValueError):
        parse('{"action": "tap", "x": 541, "y": 100}', "generic_openai", IMG, FRAME)
    # Out-of-bounds mark (frame_size is 1080x2400)
    with pytest.raises(ValueError):
        parse('{"action": "tap", "mark": 1}', "generic_openai", IMG, FRAME, marks={1: (1080, 100)})
    # Missing mark
    with pytest.raises(ValueError):
        parse('{"action": "tap", "mark": 9}', "generic_openai", IMG, FRAME, marks={1: (100, 100)})
    # Invalid uncertain type
    with pytest.raises(ValueError):
        parse('{"action": "back", "uncertain": "yes"}', "generic_openai", IMG, FRAME)
    # Invalid data type
    with pytest.raises(ValueError):
        parse('{"action": "finish", "data": [1, 2]}', "generic_openai", IMG, FRAME)
    # Unknown action
    with pytest.raises(ValueError):
        parse('{"action": "reboot"}', "generic_openai", IMG, FRAME)
    # Malformed JSON
    with pytest.raises(ValueError):
        parse("not json", "generic_openai", IMG, FRAME)


# ---------------------------------------------------------------------------
# General input validation
# ---------------------------------------------------------------------------


def test_general_validation():
    with pytest.raises(ValueError):
        parse("", "autoglm", IMG, FRAME)
    with pytest.raises(ValueError):
        parse('{"action": "back"}', "unknown_adapter", IMG, FRAME)
    with pytest.raises(ValueError):
        parse('{"action": "back"}', "generic_openai", IMG, FRAME, coordinates="500")
    with pytest.raises(ValueError):
        parse('{"action": "back"}', "generic_openai", (0, 1200), FRAME)
    with pytest.raises(ValueError):
        parse('{"action": "back"}', "generic_openai", IMG, (1080, -1))
    with pytest.raises(ValueError):
        parse('{"action": "tap", "x": true, "y": 100}', "generic_openai", IMG, FRAME)


def test_omlx_open_answer_and_multiline_finish():
    raw = '<answer>finish(message="蓝牙设置\n\n读取完成")'
    assert parse(raw, "autoglm", (540, 1080), (720, 1440))["text"] == "蓝牙设置\n\n读取完成"


@pytest.mark.parametrize("raw", [
    "{'action':'finish','text':'已开启','data':{'status':'on'}}",
    '{"action":"finish","answer":"已开启"}',
    '{"action":"finish","brief":"已开启"}',
])
def test_fast_finish_variants(raw):
    assert parse(raw, "generic_openai", IMG, FRAME)["text"] == "已开启"


@pytest.mark.parametrize("raw", [
    "{'action':'tap','x':10,'y':20}",
    "{'action':'finish','text':str(1)}",
    '{"action":"finish","text":" "}',
    '{"action":"finish","data":{}}',
])
def test_no_relaxed_injection_or_empty_finish(raw):
    with pytest.raises(ValueError):
        parse(raw, "generic_openai", IMG, FRAME)


@pytest.mark.parametrize("message", [
    {"content": "", "reasoning_content": '{"action":"tap","x":1,"y":2}'},
    {"content": '{"action":"finish"}'},
    {"content": None, "refusal": "declined"},
])
def test_fast_client_does_not_execute_reasoning_or_retry_refusals(monkeypatch, message):
    import asyncio
    from unittest.mock import AsyncMock, Mock

    from PIL import Image

    from phonestream.models import client

    response = Mock()
    response.json.return_value = {"choices": [{"message": message}]}
    monkeypatch.setattr(client, "_http_client", lambda: Mock(post=AsyncMock(return_value=response)))
    profile = dict(adapter="generic_openai", fast_model="test", base_url="http://localhost")
    general = dict(image_short_edge=100, jpeg_quality=80)
    call = client.predict(profile, "vlm_fast", "read", [], Image.new("RGB", IMG), [], general)
    if "refusal" in message:
        assert asyncio.run(call)["kind"] == "takeover"
    else:
        with pytest.raises(client.InvalidAction):
            asyncio.run(call)
