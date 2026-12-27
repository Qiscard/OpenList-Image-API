# OpenList Image API

一个纯 Python 标准库实现的 OpenList 图片 API、浏览图库、管理 WebUI 与终端管理工具。仓库只包含通用程序逻辑和默认配置，不包含用户目录、访问令牌、服务器地址或其他部署机私有数据。

> **版本说明**：下方固定链接安装已发布的 `v1.4.0`。本文功能说明以当前 `main` 分支为准，其中晚于 `v1.4.0` 的改动会进入后续版本。已安装用户可在 TUI 的维护菜单中选择“更新项目（github）”或“更新项目（gitee）”，从 `main` 获取开发版更新。

## 主要功能

- **终端 TUI**：安装 OpenList、保存 token、设置端口和监听范围、管理服务、查看状态、按来源更新、卸载、清理旧 API 残留和运行时缓存，以及打包全局迁移归档。
- **内置 OpenList 安装器**：直接安装非 Docker 二进制，自动识别架构并创建 systemd 服务；可直连 GitHub Releases，或测速四个内置镜像后选择最快可用项。
- **幻灯片浏览**：首批加载 6 张并预加载后续 2 张，保留最多 60 条播放历史，支持自动播放、页面两侧切换按钮、暂停按钮和触屏左右滑动。
- **瀑布流浏览**：每批加载 20 张，宽屏（>900 px）3 列、中等宽度（561–900 px）2 列；移动端（≤560 px）可在设置中选择单列或双列。新卡进入当前最矮列，占位时显示加载动画，接近可视区时才换链，并在滚动到页面 80% 后继续取下一批；预取下一批时底部显示缓冲动画。批量换链在后台进行，不挡住卡片入列。
- **共享随机链**：未筛选浏览时，所有访客共用当前约 4000 张的热点链，各自按 `chain`/`offset` 分页；链被看完或每 2 小时整点窗口切换到下一条，上一链在过期前仍可继续翻完。当前浏览器会记住已加载图片，刷新/重载跳过这些图；从管理页返回会恢复当前画面。仅改画质时不整页刷新。带标签/目录/大小筛选时仍各自独立随机。
- **全局不重复浏览**：所有设备密钥共享一份已展示路径池（服务端按路径去重），一张图在整个图库被看完之前只会展示一次——无论是刷新、换浏览器配置、清空站点数据还是旧密钥恢复，都不会重放看过的图片；跑完全部图片后自动开启新一轮。设备进度持久化在 `devices/*.json`，重启、换链和索引重建都不会失效。
- **批量换链**：浏览页先获取随机图片元数据并立刻入列，再通过 `POST /api/download-url` 的 `preview:true` 在后台批量解析缩略图；已完成的地址会回填到卡片上。批量失败或超时后，视口内图片再按最多 6 路并发单图请求补拉，原图签名 URL 只在灯箱或下载时解析，相同路径的并发请求会合并。
- **大图预览**：站内灯箱支持滚轮/双指缩放、捏合、拖拽、左右旋转和双击复位；签名 URL 失效时自动刷新。
- **画质选择**：列表缩略图提供 176/480/800/1280/2560 px 档位，大图提供原图/2560/1280 px 档位。只有 OpenList 返回的缩略图 URL 已包含 `width`/`height` 参数时，程序才会改写尺寸；否则沿用原缩略图 URL。
- **标签管理**：可启用点赞、分类标签、并集/交集筛选和内置“垃圾桶”标签；浏览页点赞/垃圾桶按钮使用图标，管理页垃圾列表会显示待删除图片的缩略图预览，并可从 OpenList 删除选中的原文件。
- **公告与维护模式**：支持 Markdown 公告（含 `![说明](https://...)` 公网图片）、强制阅读倒计时和按公告版本记忆关闭状态；可单独启用联系按钮，支持个人和群组两条联系方式，每条可配图片（二维码等）和跳转链接。点击按钮展开/关闭弹层，一行最多两格、宽度按条目数自适应，图片在上文字在下，无图片时只显示文字，点击图片或文字跳转对应链接。维护期间浏览相关 API 返回 503，管理员可在当前会话中使用管理令牌临时解锁。索引重建只在管理页启动，并显示无数据、日期数据、重建中或重建完毕状态。
- **实时目录浏览**：管理页按需读取 OpenList 目录树，不维护单独的目录缓存；图片索引仍需显式重建。一刻相册（OpenList `BaiduPhoto`）只作为可勾选的存储器根，不展开数百个作者子目录；重建索引时自动只收录纯数字作者目录中的图片。
- **索引与浏览性能**：重建是后台一次性任务（约 300 个作者相册时，本机 OpenList 通常约 1.5–5 分钟；对接百度一刻上游的生产机可能需要更久，根目录列举单页就常超过 10 秒），浏览随机图/瀑布流只读本地 `index.json` 再按需换链，不因作者目录数量在每次请求时重扫存储。索引列表超时 60 秒、每页 100 条；换链对 OpenList `fs/get` 等待 45 秒、批量接口最多等 25 秒（一刻单图常需十几到几十秒），并发换链 worker 为 12，避免过短超时把上游请求 cancel 成 502/空白图。一刻相册（BaiduPhoto）的 `fs/get` 每次都会枚举整个相册，因此缩略图改为按目录预热：后台线程在启动约 5 秒后遍历索引中的相册，每个相册只调用一次 `fs/list` 批量取回全部签名缩略图写入缓存（TTL 24 小时），并每 30 分钟巡检补漏，对预热超过 20 小时的相册提前续热，保证 24 小时到期前换新；浏览请求命中相册预热结果时不再触发单图 `fs/get`。
- **安全与运维**：OpenList API 只允许本机回环 HTTP 地址，服务以低权限 systemd 用户运行，配置备份不包含 token，所有下载和换链路径必须已存在于当前图片索引。

## 运行要求

- Linux + systemd，安装和 TUI 管理需要 root 或 `sudo`。
- Python 3.10 或更高版本；CI 使用 Python 3.11。
- 安装图片 API 需要 `curl`、`sha256sum` 和 `systemctl`。
- 端口检查优先使用 `ss`，缺失时回退到 `lsof`。
- OpenList 必须作为本机 HTTP 服务运行，默认地址为 `http://127.0.0.1:5244`。

生产程序从 JSON 文件、`--config` 参数和两个 token 文件读取配置；唯一读取的环境变量是首次部署引导用的 `OPENLIST_IMAGE_API_ADMIN_TOKEN`（见下文"初始管理令牌"），凭据不会以字面量形式出现在源码中。仅手动测试辅助程序 `tests/mock_openlist.py` 支持 `MOCK_STATE_DIR`。

## 初始管理令牌

全新部署会生成一份**初始管理令牌**，并写入与令牌文件同目录的 `.change-required` 标记；**首次进入管理页时会被强制要求修改**，修改前除改密接口外的所有管理操作都会返回 403。

- 若在安装时通过环境变量提供初始令牌，则使用该值（凭据只从环境读取，不会写入源码或示例）：

  ```bash
  sudo OPENLIST_IMAGE_API_ADMIN_TOKEN='<你的初始令牌>' bash install.sh
  ```

- 未提供时自动生成随机令牌，可用 TUI 菜单 5 或 `sudo openlist-image-api --print-admin-token` 查看。
- 两种方式产生的初始令牌都属于"待修改"状态；在管理页修改后标记清除，之后随时可在管理页"修改管理令牌"中更换（新令牌至少 16 位）。

## 安装

GitHub 固定版本：

```bash
curl -fsSL https://raw.githubusercontent.com/Qiscard/OpenList-Image-API/v1.4.12/install.sh | sudo bash -s -- --source github
```

Gitee 固定版本：

```bash
curl -fsSL https://gitee.com/qiscard/OpenList-Image-API/raw/v1.4.12/install.sh | sudo bash -s -- --source gitee
```

`--source auto` 优先使用 GitHub（连接超时 20 秒、整体超时 20 秒、失败后重试 2 次），失败时回退到 Gitee 并用相同超时与重试策略。固定版本安装器会下载并校验 `install.sh`、两个 Python 文件和 `VERSION` 的 SHA-256，然后创建图片 API 服务与全局管理命令。

安装完成后运行：

```bash
sudo openlist-image-api
```

推荐首次配置顺序：

1. 在 TUI 安装/部署 OpenList，并完成 OpenList 自身初始化。
2. 在 TUI 保存 OpenList API token。
3. 打开 `/admin`，粘贴管理令牌；若是全新部署，页面会强制要求设置新令牌。
4. 在管理页启动后台图片索引重建。

TUI 菜单 5 会显示管理令牌，也可直接运行：

```bash
sudo openlist-image-api --print-admin-token
```

## TUI 功能

1. 安装/部署 OpenList，可选择直连或自动测速镜像。
2. 保存 OpenList API token，内容只写入本机受限文件。
3. 修改图片 API 端口，保存前检查端口占用。
4. 设置监听范围，或启动、停止、重启图片 API 服务。
5. 查看服务、索引、监听范围、最近重建耗时和 WebUI 管理令牌。
6. 从 GitHub 或 Gitee 更新项目、卸载、清理旧 API 残留与运行时签名链接缓存，或导出全局迁移包。

OpenList 镜像测速候选：

- `https://edgeone.gh-proxy.com`
- `https://hk.gh-proxy.com`
- `https://gh-proxy.com`
- `https://gh.dpik.top`

所有镜像不可用时会回退到 GitHub 直连。图片索引请在管理页重建；TUI 不再提供后台重建入口。维护菜单中的“全局迁移”会把配置、索引/标签/缓存数据以及空的 token 占位文件打包到 `/tmp/openlist-image-api-migration-YYYYMMDD-HHMMSS.tar.gz`，不包含真实令牌内容。

## 浏览器设置与全局配置

浏览器本地偏好保存在当前访问来源的 `localStorage` 中：

- 幻灯片/瀑布流视图；
- 自动播放间隔与瀑布流间距；
- 图片文字模式和标签按钮显示；
- 标签筛选的并集/交集模式；
- 列表图片画质与大图画质；
- 浏览页主题；
- 移动端瀑布流单列/双列选择。

服务器全局配置由 `/admin` 管理：

- 图片目录；
- 新访客的文字模式；
- 目录显示开关和隐藏层数；
- 浏览页默认主题；
- 公告、QQ 联系按钮、维护模式、标签策略和日志级别。

管理页主题独立保存在浏览器中，默认暗色。多名管理员并发保存配置时，以最后一次成功保存为准。

公告的“本次关闭”实际在当前浏览器中隐藏到当天结束；“不再显示”会永久隐藏当前公告版本。公告内容或相关设置改变时版本递增，新版本会重新显示。公告图片使用 Markdown `![说明](https://example.com/notice.png)`，地址必须是可公网访问的 `http://` 或 `https://`；OpenList 签名链接过期后会失效，不适合作为公告图。

## WebUI 与 API

服务默认监听 `0.0.0.0:8790`。公网使用前还需配置主机防火墙、安全组、NAT 和 TLS/反向代理；项目本身不提供 TLS 或访问控制代理。

| 方法与路由 | 鉴权与用途 |
| --- | --- |
| `GET /`、`GET /gallery` | 返回浏览页 HTML；维护状态由页面读取公共配置后展示。 |
| `GET /admin` | 返回管理页 HTML；实际管理 API 仍需令牌。 |
| `GET /health` | 健康检查。 |
| `GET /api/status` | 图片数、索引状态、缓存统计和公共配置；重建期间包含 `index_progress` 进度对象（完成数、队列、活动任务、失败数、耗时和重试轮次）。 |
| `GET /api/public-config` | 浏览默认值、目录展示、主题、公告、维护和标签状态。 |
| `GET /api/images/random` | 获取随机图片元数据；维护模式下需要管理令牌。 |
| `GET /api/download-url?path=…&fresh=1` | 获取一张已索引图片的签名 URL；`preview=1` 时只获取缩略图且 `url` 为空；维护模式下需要管理令牌。 |
| `POST /api/download-url` | 批量获取最多 50 张已索引图片的签名 URL 或缩略图；`preview:true` 只返回缩略图，未索引、超时或解析失败项返回独立错误。 |
| `GET /download?path=…` | 服务端代理一张已索引原图并返回附件；维护模式下需要管理令牌；按客户端 IP 限流（配置 `rate_limits_enabled: false` 可关闭）。 |
| `GET /random` | 302 跳转到一张随机图片的签名 URL；维护模式下需要管理令牌。 |
| `GET /api/tagging/stats?paths=…` | 批量读取最多 50 个路径的标签统计。 |
| `GET /api/tagging/categories` | 获取分类标签计数。 |
| `POST /api/tagging/vote` | 提交点赞/踩或分类变更；匿名范围按 IP+UA 去重，token 范围要求有效管理令牌。 |
| `GET/PUT /api/admin/config` | 管理令牌；读取或保存全局配置。初始令牌待修改期间返回 403。 |
| `POST /api/admin/token` | 管理令牌；修改管理令牌（至少 16 位，且与当前不同）。初始令牌待修改期间也可调用，用于完成强制修改。 |
| `GET /api/admin/directories?path=…` | 管理令牌；实时读取 OpenList 的直接子目录。 |
| `POST /api/admin/rebuild` | 管理令牌；启动后台图片索引重建。 |
| `GET/POST /api/admin/backup` | 管理令牌；下载或恢复不含 token 的 ZIP 配置备份。 |
| `GET /api/admin/tagging/trash` | 管理令牌；读取垃圾桶路径。 |
| `POST /api/admin/tagging/trash/delete` | 管理令牌；从 OpenList 永久删除选中或全部垃圾图片。 |
| `POST /api/admin/tagging/reset?path=…` | 管理令牌；重置指定图片或全部标签数据。 |

### 随机图片参数

`GET /api/images/random` 支持：

- `count`：1–50，默认 1；符合条件的图片不足时可能随机重复。
- `folder`：只选择该虚拟目录下的图片。
- `min_size` / `max_size`：支持 `b`、`k`/`kb`、`m`/`mb`、`g`/`gb`，例如 `500kb`。
- 重复的 `tag`（或 `tags`）：按分类标签筛选。
- `filter_mode=union|intersect`：任一标签匹配或全部标签匹配。

为缩短首包延迟，随机接口只返回索引元数据和缓存中的 URL/缩略图；未缓存项可能带 `url: ""`、`thumbnail: ""`、`needs_url: true`。浏览页随后提交当前批次的路径，先批量获取预览缩略图，再按需解析原图。

### 批量换链请求

```json
{
  "paths": ["/gallery/a.jpg", "/gallery/b.jpg"],
  "fresh": false,
  "preview": true
}
```

`preview: true` 只解析缩略图，响应中的 `url` 保持为空；省略该字段时解析原图签名 URL。服务端最多处理 50 个有效去重路径，单批等待上限为 25 秒，超时、未索引和上游失败会在对应项返回 `error`。超时后上游解析仍继续填缓存，不取消。`fresh=true` 会刷新已缓存的 URL 或缩略图。浏览器批量预览请求失败时，会退回最多 6 路并发的单图请求。

大图中的“下载”按钮会刷新并点击 OpenList 签名 URL；独立的 `/download` 路由用于需要服务端附件代理语义的 API 调用方。

## 缓存与并发

- 服务共享 12 个 URL 解析线程，同时对 OpenList `fs/get` 的全局并发上限为 4；浏览器批量预览失败后的单图补偿队列最多并发 6 路。
- 相同路径、相同模式的并发未命中会合并为一次 OpenList 请求，即使缓存容量为 0 也生效。
- 相册级缩略图预热：`url_cache_size > 0` 时，后台预热线程按索引目录调用 `fs/list` 一次取回整册缩略图（如一刻相册单次 `fs/list` 可返回数千张签名缩略图），并以 24 小时 TTL 记录已预热目录；后台每 30 分钟巡检，对超过 20 小时的相册提前续热，避免到期瞬间回源等待；`/api/download-url` 命中预热结果后不再逐图 `fs/get`。无缩略图的目录仍回退到 `fs/get`，关闭缓存容量时预热不生效。
- 源码缺省配置的缓存容量为 0；安装器生成的部署配置使用 4000 条、7200 秒。源码允许 `url_cache_size` 0–300000、`url_cache_ttl_seconds` 0–172800 秒，大图库部署可设置如 `250000` / `86400`。
- 当缓存容量大于 0 时，TTL 内的 URL/缩略图会持久化到状态目录的 SQLite 数据库 `url_cache.sqlite3`（`entries` 与 `albums` 两张表，启动时自动导入并重命名旧版 `url_cache.json` 为 `url_cache.json.migrated`，重启后仍可复用）；容量为 0 时不写入持久化缓存。
- TUI 的“清理残留与缓存”会删除 `url_cache.json`、`url_cache.sqlite3` 及其 `-wal`/`-shm` 文件并重启服务；仅重启服务不会删除持久化缓存文件。
- 旧安装配置中的 200 条/240 秒或 1000 条/1800 秒会迁移为 4000 条/7200 秒。
- `rate_limits_enabled`（缺省 `true`）控制 `/download` 与标签投票按客户端 IP 的限流；对经反向代理/SSH 隧道转发且不区分来源 IP 的部署，可在配置文件关闭限流并配合 `trusted_proxies`（可信代理 IP/CIDR 列表）读取 `X-Forwarded-For`。

## 安全说明

- 图片 API 以专用低权限用户 `openlist-image` 运行，不以 root 运行。
- `openlist_api_url` 只允许带端口的本机回环 HTTP 地址，避免把 OpenList token 发送到外部服务。
- 管理令牌使用常量时间比较；token 范围标签操作要求有效管理令牌。
- 下载和签名换链接口拒绝不在当前图片索引中的路径。
- WebUI 只能修改白名单中的服务器配置，不能修改 OpenList API 地址、token 文件路径或图片扩展名。
- 配置备份排除 OpenList token 文件和管理 token 文件路径，不包含任何 token 内容。
- 完全卸载会删除本项目安装的 OpenList 二进制、服务、配置与本地状态；独立数据必须提前备份。
- 不要将管理令牌、OpenList token 或部署机配置提交到 Git。

## 开发与验证

本地执行与 CI 相同的检查：

```bash
python3 -m py_compile src/openlist_image_api.py src/openlist_tui.py
python3 -m unittest discover -s tests -v
bash -n install.sh
sha256sum --check SHA256SUMS
! grep -q $'\r' install.sh
```

测试使用标准库 `unittest`。前端结构仍由字符串断言覆盖；若本机已安装 Playwright Chromium，还会额外跑 `tests/test_browser_smoke.py` 的无头浏览器冒烟（浏览页加载、公共配置、随机图与瀑布流首批）。CI 默认不强制安装 Playwright。

源码或安装文件改变后重新生成校验清单：

```bash
sha256sum install.sh src/openlist_image_api.py src/openlist_tui.py src/webui/admin.html src/webui/gallery.html src/webui/icon.svg src/webui/manifest.webmanifest src/webui/sw.js VERSION > SHA256SUMS
```

发布新版本时必须同步更新：

1. `VERSION`；
2. `install.sh` 中的 `RELEASE_REF`；
3. `README.md` 的固定版本安装链接；
4. `SHA256SUMS`；
5. GitHub 与 Gitee 的同名标签。

固定标签、文档版本和校验清单必须来自同一提交。`--update` 始终从 `main` 拉取，不受首次安装标签限制。

更多架构与运维细节见 [CODE_WIKI.md](CODE_WIKI.md)。

## License

MIT
