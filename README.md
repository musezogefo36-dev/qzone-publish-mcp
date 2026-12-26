# qzone-publish-mcp

一个面向 Agent 的 QQ 空间发布 MCP(stdio)。它把文字、单图和结构化文章先编译为统一的 `RenderPlan v1`,再按已经验证过的能力边界发布或整单拒绝,不会为了“看起来支持”而把图注、视频、混排顺序偷偷降级。

> 状态说明:当前版本的文字发布与单图发布已有真实回查证据;`publish_content` 的 dry-run、blocks/Markdown 编译和顺序保留已经实现,但非 dry-run 的真实发布仍只允许已验证的单段落形状。视频写入、图片图注、混排和多图在未通过严格平台回查前会明确拒绝,视频错误码为 `VIDEO_PUBLISH_FROZEN`,不会调用发布运行时。

## 快速开始

要求 Python 3.10+。

```bash
python -m venv .venv
source .venv/bin/activate
pip install .
qzone-mcp capabilities
```

后续真发布还需要本机已登录的 Chrome 会话,并且运行时只在内存中使用凭据,不写入仓库、不打印 Cookie 明文。Linux/GNOME 环境通常通过系统钥匙串读取 Chrome 的安全存储;其他平台可能需要额外配置。没有有效登录态时,工具会返回认证错误,不会猜测或伪造成功。

## MCP 客户端配置

把下面的命令填到支持 stdio MCP 的客户端中:

```json
{
  "mcpServers": {
    "qzone": {
      "command": "qzone-mcp",
      "args": ["serve"],
      "env": {
        "QZONE_CONTENT_ROOT": "/absolute/path/to/content-root"
      }
    }
  }
}
```

`QZONE_CONTENT_ROOT` 下的图片和 Markdown 入口只能使用相对路径,避免服务读取任意磁盘文件。

## 工具

| 工具 | 用途 | 写入 |
|---|---|---|
| `get_capabilities` | 返回当前静态能力矩阵 | 否 |
| `publish_content` | 编译 blocks 或 Markdown;dry-run 返回 RenderPlan;真实发布仅允许已验证形状 | 是(仅验证形状) |
| `publish_text` | 发布纯文字帖 | 是 |
| `publish_image` | 发布文字+单图帖 | 是 |
| `verify_post` | 按 `tid` 只读回查帖子 | 否 |
| `inspect_video_status` | 只读检查视频链路证据 | 否 |
| `verify_video_evidence` | 离线严格判定视频证据,不联网 | 否 |

没有 `publish_video` 工具,这是刻意的:QQ 空间公开视频说说必须同时满足公开权限、作者身份、真实 mood id、正文逐字一致、同一 `sVid` 和可播放媒体证据。相册资源(`appid=4`)或页面 DOM id 不能冒充公开视频发布成功。

## `publish_content` 示例

顶层只接受 `document`、`options`、`version`、`draft`、`markdown_entry`。`dry_run` 必须放在 `options.dry_run`,顶层放 `dry_run` 会被拒绝。媒体路径和 Markdown 入口都相对于 `QZONE_CONTENT_ROOT`。

结构化 blocks 预检:

```json
{
  "document": {
    "source_format": "blocks",
    "blocks": [
      {"type": "paragraph", "text": "导语段落"},
      {"type": "image", "path": "assets/one.png", "caption": "图片说明"},
      {"type": "paragraph", "text": "收尾段落"}
    ]
  },
  "options": {"dry_run": true},
  "version": 1
}
```

Markdown 预检会编译成同一种 `RenderPlan v1`:

```json
{
  "document": {"source_format": "markdown", "entry": "article.md"},
  "options": {"dry_run": true},
  "version": 1
}
```

命令行预检:

```bash
qzone-mcp publish-content --document-json '{"source_format":"blocks","blocks":[{"type":"paragraph","text":"你好"}]}' --options-json '{"dry_run": true}'
```

## 兼容脚本

仓库仍保留 `scripts/qzone_publish.py` 作为兼容入口,支持文字帖、单图帖和只读回查。不要把真实 `tid`、Cookie、token 或本机 profile 写入公开文件或 issue。

## 开发与测试

```bash
pip install -e '.[dev,images]'
pytest -q
bash scripts/verify_package_release.sh
```

`verify_package_release.sh` 会构建 wheel/sdist、在临时虚拟环境安装 wheel,并通过 stdio harness 做黑盒验证;它不需要 QQ 登录态,也不会发布帖子。

## 设计原则

- 一篇文章先编译成有序 RenderPlan,再决定是否可发布。
- 未验证的组合整单拒绝(`CAPABILITY_MISMATCH`),拒绝路径写入次数为 0。
- 发布成功必须有真实回查证据;接口返回成功不等于平台结果成立。
- 凭据只在运行时内存中处理,不进入工具返回值、日志或仓库。
- 视频能力解冻条件是严格的公开 `appid=311` 同候选回查,不是单次上传完成。

## 许可

MIT,见 [LICENSE](LICENSE)。
