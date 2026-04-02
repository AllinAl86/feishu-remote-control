#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Markdown → 手机端适配 HTML 转换器
用法: python md2html.py input.md [output.html]
如不指定输出文件名，自动生成同名 .html
"""
import sys
import os
import tempfile
import markdown
from datetime import datetime

# 手机端适配 HTML 模板
HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=2.0">
<title>{title}</title>
<style>
  :root {{
    --bg: #faf6f1;
    --card: #f0ebe3;
    --text: #3d3229;
    --heading: #1a1008;
    --accent: #b8860b;
    --border: #ddd5c8;
    --code-bg: #eee8dd;
    --success: #5a8a4a;
    --warning: #c87e2a;
  }}
  * {{ margin: 0; padding: 0; box-sizing: border-box; }}
  body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.8;
    font-size: 15px;
    padding: 16px;
    padding-bottom: 60px;
    -webkit-font-smoothing: antialiased;
  }}
  .container {{
    max-width: 800px;
    margin: 0 auto;
  }}
  /* 标题 */
  h1 {{ font-size: 1.6em; color: var(--heading); margin: 24px 0 12px; padding-bottom: 8px; border-bottom: 2px solid var(--accent); }}
  h2 {{ font-size: 1.35em; color: var(--accent); margin: 20px 0 10px; padding-bottom: 6px; border-bottom: 1px solid var(--border); }}
  h3 {{ font-size: 1.15em; color: var(--heading); margin: 16px 0 8px; }}
  h4 {{ font-size: 1.05em; color: var(--text); margin: 12px 0 6px; }}
  /* 段落和列表 */
  p {{ margin: 8px 0; }}
  ul, ol {{ padding-left: 20px; margin: 8px 0; }}
  li {{ margin: 4px 0; }}
  /* 表格 - 手机端横向滚动 */
  .table-wrapper {{ overflow-x: auto; -webkit-overflow-scrolling: touch; margin: 12px 0; border-radius: 8px; }}
  table {{
    border-collapse: collapse;
    width: 100%;
    min-width: 320px;
    font-size: 14px;
    background: var(--card);
    border-radius: 8px;
    overflow: hidden;
  }}
  th {{
    background: var(--accent);
    color: #fff;
    font-weight: 600;
    padding: 10px 12px;
    text-align: left;
    white-space: nowrap;
  }}
  td {{
    padding: 8px 12px;
    border-bottom: 1px solid var(--border);
    vertical-align: top;
  }}
  tr:last-child td {{ border-bottom: none; }}
  tr:nth-child(even) {{ background: rgba(255,255,255,0.03); }}
  /* 代码 */
  code {{
    background: var(--code-bg);
    padding: 2px 6px;
    border-radius: 4px;
    font-size: 0.9em;
    color: var(--accent);
    font-family: "SF Mono", "Fira Code", monospace;
  }}
  pre {{
    background: var(--code-bg);
    padding: 12px;
    border-radius: 8px;
    overflow-x: auto;
    -webkit-overflow-scrolling: touch;
    margin: 12px 0;
    border: 1px solid var(--border);
  }}
  pre code {{ background: none; padding: 0; color: var(--text); }}
  /* 引用 */
  blockquote {{
    border-left: 3px solid var(--accent);
    padding: 8px 12px;
    margin: 12px 0;
    background: rgba(79, 195, 247, 0.08);
    border-radius: 0 8px 8px 0;
    font-size: 0.95em;
  }}
  /* 分隔线 */
  hr {{
    border: none;
    border-top: 1px solid var(--border);
    margin: 20px 0;
  }}
  /* 加粗和强调 */
  strong {{ color: var(--heading); font-weight: 600; }}
  em {{ color: var(--warning); font-style: normal; }}
  /* 链接 */
  a {{ color: var(--accent); text-decoration: none; }}
  a:hover {{ text-decoration: underline; }}
  /* 删除线 */
  del {{ color: #888; }}
  /* 复选框样式 */
  li {{ list-style-position: outside; }}
  /* 底部信息 */
  .footer {{
    margin-top: 32px;
    padding-top: 12px;
    border-top: 1px solid var(--border);
    font-size: 12px;
    color: #666;
    text-align: center;
  }}
  /* emoji 不截断 */
  .emoji {{ font-style: normal; }}
</style>
</head>
<body>
<div class="container">
{content}
<div class="footer">生成于 {timestamp}</div>
</div>
<script>
// 给所有 table 包一层 div 实现横向滚动
document.querySelectorAll('table').forEach(function(table) {{
  if (!table.parentElement.classList.contains('table-wrapper')) {{
    var wrapper = document.createElement('div');
    wrapper.className = 'table-wrapper';
    table.parentNode.insertBefore(wrapper, table);
    wrapper.appendChild(table);
  }}
}});
</script>
</body>
</html>"""


def convert(input_path, output_path=None):
    """将 Markdown 文件转为手机端适配的 HTML"""
    if not os.path.exists(input_path):
        print(f"❌ 文件不存在: {input_path}")
        sys.exit(1)

    with open(input_path, "r", encoding="utf-8") as f:
        md_text = f.read()

    # 预处理：确保表格块前后有空行（否则 tables 扩展无法识别）
    # 同时规范化换行符
    md_text = md_text.replace("\r\n", "\n")
    lines = md_text.split("\n")
    processed = []
    in_table = False
    for i, line in enumerate(lines):
        stripped = line.strip()
        is_table_line = stripped.startswith("|") and stripped.endswith("|") and "|" in stripped[1:-1]
        if is_table_line and not in_table:
            # 表格开始，确保前面有空行
            if processed and processed[-1].strip() != "":
                processed.append("")
            in_table = True
        elif not is_table_line and in_table:
            # 表格结束，确保后面有空行
            if stripped != "":
                processed.append("")
            in_table = False
        processed.append(line)
    md_text = "\n".join(processed)

    # 转换 Markdown → HTML
    extensions = ["tables", "fenced_code", "nl2br", "sane_lists", "smarty"]
    html_body = markdown.markdown(md_text, extensions=extensions)

    # 提取标题
    title = os.path.splitext(os.path.basename(input_path))[0]
    for line in md_text.split("\n"):
        if line.startswith("# "):
            title = line.lstrip("# ").strip()
            break

    # 生成完整 HTML
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    html = HTML_TEMPLATE.format(
        title=title,
        content=html_body,
        timestamp=timestamp,
    )

    # 输出文件（默认生成到临时目录，避免污染项目文件夹）
    if output_path is None:
        basename = os.path.splitext(os.path.basename(input_path))[0]
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_path = os.path.join(tempfile.gettempdir(), f"{basename}_{ts}.html")

    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html)

    print(f"✅ 已生成: {output_path}")
    print(f"   大小: {len(html):,} 字节")
    return output_path


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python md2html.py input.md [output.html]")
        sys.exit(1)

    input_file = sys.argv[1]
    output_file = sys.argv[2] if len(sys.argv) > 2 else None
    convert(input_file, output_file)
