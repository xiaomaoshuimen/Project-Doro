"""手动调用一次聊天模型的练习，运行会消耗 API 额度。"""
import sys
from pathlib import Path
from openai import OpenAI


if __name__ == "__main__":
    project = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(project))
    from services.credentials import read_key
    api_key = read_key(project)

    if not api_key:
        print("没有读到密钥，请检查 .env 文件。")
        raise SystemExit

    else:
        client = OpenAI(
            api_key=api_key,
            base_url="https://api.deepseek.com"
        )

        messages = [
            {"role": "system", "content": "你叫Doro，说话自然、俏皮。"},
            {"role": "user", "content": "你好，Doro！用一句话介绍一下自己吧。"}
        ]

        response = client.chat.completions.create(
            model="deepseek-flash",
            messages=messages,
            extra_body={"thinking": {"type": "disabled"}}
        )

        reply = response.choices[0].message.content

        print("Doro：", reply)
    print(type(response))
    print(type(response.choices))
    print(response.choices[0].message.role)
    print(response.choices[0].message.content)
    print(response.usage)
