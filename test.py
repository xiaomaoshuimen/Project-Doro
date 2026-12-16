from dotenv import dotenv_values
from openai import OpenAI

config = dotenv_values(".env")
api_key = config.get("DEEPSEEK_API_KEY")

if not api_key:
    print("没有读到密钥，请检查 .env 文件。")
    raise SystemExit

else:
    client = OpenAI(
        api_key=api_key,
        base_url="https://api.deepseek.com"
    )

    messages = [
        {"role": "system", "content": "你叫汐月，说话自然、俏皮。"},
        {"role": "user", "content": "你好，汐月！用一句话介绍一下自己吧。"}
    ]

    response = client.chat.completions.create(
        model="deepseek-flash",
        messages=messages,
        extra_body={"thinking": {"type": "disabled"}}
    )

    reply = response.choices[0].message.content

    print("汐月：", reply)
print(type(response))
print(type(response.choices))
print(response.choices[0].message.role)
print(response.choices[0].message.content)
print(response.usage)