import json

history = [
    {"role": "user", "content": "你好"},
    {"role": "assistant", "content": "你好呀！"}
]

result = json.dumps(history, ensure_ascii=False, indent=4)

with open("test.json", "w", encoding="utf-8") as f:
    f.write(result)