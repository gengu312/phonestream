"""One mandatory policy for all control paths, including resumed steps."""

import json
import re
import unicodedata
from urllib.parse import unquote

RED = re.compile(
    r"支付|付款|付钱|转账|转帐|汇款|购买|结算|下单|提交订单|确认订单|去买|买单|扣款|充值|"
    r"密码|口令|验证码|驗證碼|付款碼|支付碼|轉帳|轉賬|結算|購買|密碼|授權|權限|校验码|动态码|登录|登入|生物识别|指纹|刷脸|人脸|面容|"
    r"允许|权限|授权|设备管理器|无障碍服务|安装未知|恢复出厂|清除所有数据|"
    r"pay(?:ment|now|pal)?|checkout|transfer|placeorder|buy(?:now)?|purchase|"
    r"pass(?:word|code|key)|verificationcode|onetimecode|otp|biometric|fingerprint|faceid|"
    r"securitycode|enterpin|unlock|signin|login|permission|allow|authorize|deviceadmin|factoryreset"
)
YELLOW = re.compile(
    r"发送|(?<!或)发消息|发给|转发|发布|分享|删除|移除|清空|卸载|修改设置|(?<![已未])(?:开启|关闭)|切换|启用|禁用|提交|保存|确认|确定|send|share|delete|remove|submit|publish|enable|disable|turnon|turnoff|save|confirm"
)


def normalize(text):
    for _ in range(3):
        text = unquote(text)
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


def classify(action, items, goal=""):
    fields = [goal, json.dumps(action, ensure_ascii=False), *(i["text"] for i in items)]
    text = normalize(" ".join(fields))
    if (
        action["kind"] == "takeover"
        or RED.search(text)
        or (
            action["kind"] == "type" and re.fullmatch(r"\d{4,8}", normalize(action.get("text", "")))
        )
    ):
        return "red"
    if action["kind"] in {"tap", "swipe", "type"} and not items:
        return "red"
    if YELLOW.search(text):
        return "yellow"
    return "green"
