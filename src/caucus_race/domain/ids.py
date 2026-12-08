"""エンティティの ID。

データはメンバーが別々のブランチで編集して git でマージするため、連番だと ID が重複する。
`ST-k7m2qx` のような、接頭辞と短いランダムな文字列にする。
"""

import secrets

# 見間違えやすい文字（0 o 1 l i）を除いた小文字と数字
ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"
ID_LENGTH = 6


def new_id(prefix: str) -> str:
    return f"{prefix}-{''.join(secrets.choice(ALPHABET) for _ in range(ID_LENGTH))}"
