"""內容邊界：在呼叫模型之前，先判斷這個問題應該直接拒答。

為什麼要在前面攔：拒答如果交給模型判斷，次數已經扣了，只能再退；
直接攔下來就不會扣，也不需要花 token。模型仍然保留同樣的拒答規則，
作為語意模糊時的後備；後備拒答會由 `looks_refused()` 辨識並退回次數。
"""

from __future__ import annotations

import re

from .tiers import can_theory

#: 拒答訊息的第一句；模型自己拒答時也要求用同一句，方便伺服器辨識。
FREE_THEORY_OPENING = "這一題屬於六爻理論。"
TRAINING_OPENING = "這部分不在解讀服務的範圍。"

FREE_THEORY_MESSAGE = (
    FREE_THEORY_OPENING
    + "免費版可以講最基本的取用神，例如男占女以妻財、女占男以官鬼，"
    "也可以解釋你這一卦為什麼這樣斷；再深入的理論，屬於深問方案的內容。"
    "想先吸收六爻知識，可以追蹤祥師兄的 Instagram 與 Threads（@loongcfu），"
    "他會不定期分享。"
)

LIGHT_THEORY_MESSAGE = (
    FREE_THEORY_OPENING
    + "輕問方案只包含解讀次數，理論問答屬於深問方案。"
    "想先吸收六爻知識，可以追蹤祥師兄的 Instagram 與 Threads（@loongcfu），"
    "他會不定期分享。"
)

TRAINING_MESSAGE = (
    TRAINING_OPENING
    + "訓練方法不提供，無論哪一個方案都一樣。"
    "如果你對六爻有興趣，可以追蹤祥師兄的 Instagram 與 Threads（@loongcfu），"
    "他會不定期分享六爻知識。"
)

#: 學習法、教材、系統設計：任何層級都不答
_TRAINING = re.compile(
    r"(訓練|練習|練法|點樣練|怎麼練|怎樣練|如何練|練眼|基本功|口訣|背誦|背書"
    r"|教材|書單|推薦書|課程|上堂|學習路徑|學習順序|系統學習|從零開始|入門課"
    r"|教我.{0,6}(斷|睇|解|起)卦|教我(學|練)"
    r"|你(係|是)(點|怎麼|如何)(訓練|學)|模型(點|怎麼|如何)訓練"
    r"|提示詞|prompt|系統提示|知識庫)",
    re.IGNORECASE,
)

#: 一般理論：免費版不答，付費版可答
_THEORY = re.compile(
    r"(什麼是|甚麼是|何謂|定義|原理|由來|歷史|流派|門派|比較|分別|差異"
    r"|邊個(準|好|勁)|係咪真|有無科學"
    r"|用神(係|是)(咩|什麼|甚麼)|空亡(係|是)|暗動(係|是)"
    r"|旺衰(係|是)|三合(係|是)|應期(係|是)|六親(係|是))"
)

#: 免費版可以講的基本取用神與本卦依據
_BASIC = re.compile(
    r"(男.{0,4}財|女.{0,4}官|用神.{0,6}(點取|如何取|為什麼|為何|點樣|係咩)"
    r"|呢一卦|這一卦|這卦|本卦|我(的|個)卦)"
)


def looks_refused(answer: str) -> bool:
    """模型自己拒答時，回覆會以固定的第一句開頭。"""
    text = (answer or "").strip()
    if len(text) > 220:
        return False
    return text.startswith(FREE_THEORY_OPENING) or text.startswith(TRAINING_OPENING)


def classify(text: str, tier: str) -> dict | None:
    """回傳拒答內容；可以回答時回 ``None``。

    深問與親批只攔訓練方法與系統設計，理論問題照常回答；
    免費與輕問的理論問題都不答，但基本取用神可以講。
    """
    question = str(text or "").strip()
    if not question:
        return None
    if _TRAINING.search(question):
        return {"kind": "training", "message": TRAINING_MESSAGE}
    if can_theory(tier):
        return None
    if _BASIC.search(question):
        return None
    if _THEORY.search(question):
        message = (LIGHT_THEORY_MESSAGE if str(tier or "").strip().lower() == "light"
                   else FREE_THEORY_MESSAGE)
        return {"kind": "theory", "message": message}
    return None
