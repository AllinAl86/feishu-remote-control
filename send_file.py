# -*- coding: utf-8 -*-
"""
飞书文件发送工具
通过飞书 API 向指定用户发送文件（支持文件附件和文本回退）

使用方法:
    python send_file.py <文件路径>
    python send_file.py <文件路径> --text  # 强制以文本方式发送
"""
import json
import sys
import os
import io
import requests
import re

# 修复 Windows GBK 终端下 emoji 输出报错
if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')

# ===================== 配置 =====================
APP_ID = os.environ.get("FEISHU_APP_ID", "")
APP_SECRET = os.environ.get("FEISHU_APP_SECRET", "")
USER_OPEN_ID = os.environ.get("FEISHU_USER_OPEN_ID", "")
MAX_TEXT_CHUNK = 3500  # 文本分段最大长度
# ================================================


def get_token():
    """获取飞书 tenant_access_token"""
    r = requests.post(
        "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
        json={"app_id": APP_ID, "app_secret": APP_SECRET}
    )
    data = r.json()
    if data.get("code") != 0:
        print(f"❌ 获取 token 失败: {data}")
        return None
    return data["tenant_access_token"]


def send_text(token, text):
    """发送文本消息"""
    h = {"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"}
    r = requests.post(
        "https://open.feishu.cn/open-apis/im/v1/messages",
        headers=h, params={"receive_id_type": "open_id"},
        json={
            "receive_id": USER_OPEN_ID,
            "msg_type": "text",
            "content": json.dumps({"text": text})
        }
    )
    return r.json().get("code") == 0


def send_file_as_attachment(token, file_path):
    """以附件形式发送文件"""
    h_auth = {"Authorization": f"Bearer {token}"}
    h_json = {"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"}
    file_name = os.path.basename(file_path)

    # 上传文件
    print(f"📤 上传文件: {file_name}")
    with open(file_path, "rb") as f:
        r = requests.post(
            "https://open.feishu.cn/open-apis/im/v1/files",
            headers=h_auth,
            data={"file_type": "stream", "file_name": file_name},
            files={"file": f}
        )
    data = r.json()
    if data.get("code") != 0:
        print(f"⚠️ 文件上传失败: code={data.get('code')} msg={data.get('msg')}")
        return False

    file_key = data["data"]["file_key"]
    print(f"✅ 上传成功: {file_key}")

    # 发送文件消息
    r2 = requests.post(
        "https://open.feishu.cn/open-apis/im/v1/messages",
        headers=h_json, params={"receive_id_type": "open_id"},
        json={
            "receive_id": USER_OPEN_ID,
            "msg_type": "file",
            "content": json.dumps({"file_key": file_key})
        }
    )
    if r2.json().get("code") == 0:
        print("✅ 文件发送成功！")
        return True
    else:
        print(f"❌ 文件消息发送失败: {r2.json()}")
        return False


def send_file_as_text(token, file_path):
    """以文本分段方式发送文件内容"""
    file_name = os.path.basename(file_path)
    with open(file_path, "r", encoding="utf-8") as f:
        content = f.read()

    # 清理用于作为纯文本复制的 Markdown 符号
    if file_path.endswith('.md'):
        content = re.sub(r'^\s*>\s?', '', content, flags=re.MULTILINE)  # 删除引用箭头 >
        content = re.sub(r'\*\*(.*?)\*\*', r'\1', content)  # 删除粗体 **
        content = re.sub(r'\_\_(.*?)\_\_', r'\1', content)  # 删除粗体 __
        content = re.sub(r'^\s*#{1,6}\s+', '', content, flags=re.MULTILINE)  # 删除标题 #

    # 分段
    chunks = []
    while len(content) > MAX_TEXT_CHUNK:
        cut = content.rfind('\n', 0, MAX_TEXT_CHUNK)
        if cut <= 0:
            cut = MAX_TEXT_CHUNK
        chunks.append(content[:cut])
        content = content[cut:].lstrip('\n')
    if content:
        chunks.append(content)

    print(f"📝 以文本方式发送 {file_name}（共 {len(chunks)} 段）")
    success = 0
    for i, chunk in enumerate(chunks):
        prefix = f"📄 {file_name} ({i+1}/{len(chunks)})\n\n" if len(chunks) > 1 else f"📄 {file_name}\n\n"
        if send_text(token, f"{prefix}{chunk}"):
            success += 1
            print(f"  ✅ 第 {i+1}/{len(chunks)} 段")
        else:
            print(f"  ❌ 第 {i+1}/{len(chunks)} 段失败")

    return success == len(chunks)


def main():
    if len(sys.argv) < 2:
        print("用法: python send_file.py <文件路径> [--text]")
        print("  --text: 强制以文本方式发送（适用于 .md/.txt 等文本文件）")
        sys.exit(1)

    file_path = sys.argv[1]
    force_text = "--text" in sys.argv

    if not os.path.exists(file_path):
        print(f"❌ 文件不存在: {file_path}")
        sys.exit(1)

    token = get_token()
    if not token:
        sys.exit(1)

    if force_text:
        # 强制文本模式
        ok = send_file_as_text(token, file_path)
    else:
        # 先尝试附件方式，失败则回退到文本方式
        ok = send_file_as_attachment(token, file_path)
        if not ok and file_path.endswith(('.md', '.txt', '.py', '.json', '.csv')):
            print("\n🔄 回退到文本方式发送...")
            ok = send_file_as_text(token, file_path)

    # .md 文件自动转 HTML 并额外发送（方便手机端阅读）
    if ok and file_path.endswith('.md') and '--no-html' not in sys.argv:
        html_path = None
        try:
            script_dir = os.path.dirname(os.path.abspath(__file__))
            md2html_script = os.path.join(script_dir, 'md2html.py')
            if os.path.exists(md2html_script):
                # 动态导入转换器
                import importlib.util
                spec = importlib.util.spec_from_file_location("md2html", md2html_script)
                md2html = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(md2html)
                # 转换并发送
                html_path = md2html.convert(file_path)
                print(f"\n📱 自动发送 HTML 版本...")
                send_file_as_attachment(token, html_path)
        except Exception as e:
            print(f"⚠️ HTML 自动转换跳过: {e}")
        finally:
            # 清理临时 HTML 文件
            if html_path and os.path.exists(html_path):
                try:
                    os.remove(html_path)
                except Exception:
                    pass

    if ok:
        print("\n🎉 完成！")
    else:
        print("\n❌ 发送失败")
        sys.exit(1)


if __name__ == "__main__":
    main()
