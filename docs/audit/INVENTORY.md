# Poji launcher 现状清单（Inventory）

> 审计快照：`main` @ `8e75f75`（2026-12-20），审计分支 `audit/poji-core`。
> 行号以该快照为准；本文件只描述现状，不提出改动。配套：[架构审计](ARCHITECTURE_AUDIT.md)、[Poji Core](POJI_CORE.md)、[迁移路线图](MIGRATION_ROADMAP.md)、[兼容性与验收](COMPATIBILITY_ACCEPTANCE.md)、[测试基线](TEST_BASELINE.md)。

## 1. 代码规模与形态

| 层 | 文件 | 行数/大小 | 说明 |
|---|---|---|---|
| 后端 | `app.py` | 7,354 行 / 378 KB | 单文件：模型、角色、会话、积木、工具、代理、HTTP、SSH；177 个顶层函数、4 个类（Handler 含 14 个方法）、49 个路由分支 |
| 后端 | `image_crawler.py` | 337 行 / 14 KB | 无 Key 图片抓取/下载辅助模块 |
| 前端入口 | `static/index.html` | 952 行 / 109 KB | 单页骨架：10 个 widget、模态框、设置/角色/高级/滤镜面板 |
| 前端 | `static/js/app.js` | 4,326 行 / 191 KB | 全局状态与编排：聊天、角色、设置、定位/地图/天气、记忆、audio/video/browser/ttt/assist |
| 前端 | `static/js/advanced.js` | 2,160 行 / 103 KB | 双角色舞台、积木编辑器、运行日志、自动保存 |
| 前端 | `static/js/filters.js` | 649 行 / 26 KB | 8 个内置滤镜 + 自定义 JSON/JS/CSS、overlay、VCD 时钟 |
| 前端 | `static/js/midi.js` | 1,585 行 / 94 KB | SMF 解析/导出、27 音色 WebAudio 合成、生成式编曲、钢琴卷帘 |
| 前端 | `static/js/tv.js` | 321 行 / 16 KB | 世界电视台（HLS.js + 本机代理） |
| 前端 | `static/js/radio.js` | 727 行 / 29 KB | 世界电台（本地精选 + Radio Browser + MSE 流） |
| 前端 | `static/js/ssh.js` | 433 行 / 18 KB | SSH 连接与命令终端 |
| 样式 | `static/css/*.css` | 4 文件 / 2,043 行 / 158 KB | aero / advanced / filters / widgets；全部全局加载 |
| 第三方 | `static/js/vendor/hls.min.js` | 415 KB | HLS.js 本地打包（Apache-2.0） |
| 测试 | `tests/*.py` | 4 文件（含本审计新增）/ 1,303 行 | 原 72 项 + 本审计契约测试 15 项 = 87 项 |
| 文档 | `README.md` 等 | 约 1,000+ 行 | 中文为主 + 英文简介；`FILTERS.md` 与 `static/FILTERS.md` 两份副本 |

**形态判断**：单进程、单页、零构建、classic script（非 ES module）；Python 标准库 HTTP + 原生 HTML/CSS/JS；数据为本地 JSON/Markdown + 浏览器 `localStorage`。没有数据库、消息队列、构建链、前端框架或后端 Web 框架。

## 2. 功能清单

| 域 | 功能 | 用户入口 | 后端实现（app.py 位置） | 前端/存储 | 备注/耦合 |
|---|---|---|---|---|---|
| 角色 | 角色列表/读取/编辑/删除/导出/导入 | 角色工作台、`/api/characters*` | `list_characters`/`load_character`/`save_character`、`Handler.export_character`/`import_character` | `app.js` 角色编辑；`data/characters/*.json`；角色包 `{type,version,character,assets}` | 归一化、素材重写、角色包导入与角色保存强耦合 |
| 角色 | 表情/服装/背景/触摸/布局 | 角色工作台 | `normalize_outfits`/`normalize_backgrounds`/`apply_active_outfit` | `static/assets/characters/*`、`backgrounds`；`poji.scene.<id>` | 表达式镜像到当前 outfit；整包 POST 保存 |
| 角色 | 双角色同屏/对话对象/位置/大小 | 高级模式/舞台 | 请求体 `other_name`、`dualContext`；后端只读当前选择 | `advanced.js` + `app.js`；`poji.dual` | 大量直接改写全局 `state` 与舞台 DOM |
| 对话 | 普通聊天 / 图片对话 / 触摸 / 主动搭话 / 井字棋 | 对话区、触摸区、定时/媒体触发、棋盘 | `Handler.handle_chat`、`handle_proactive`、`handle_tictactoe` | `app.js`；`data/sessions`、`data/stories` | 5 个入口共用 `handle_chat` 或复制其提示词/模型流程 |
| 对话 | 历史/会话/故事线 | 记忆页 | `load_session`/`save_session`/`sessions_list`/`last_session`/`append_story` | `data/sessions/*.json`、`data/stories/*.md` | 会话整包读写；story 只追加 |
| 对话 | 破甲模式（默认开启） | 设置 → 对话与记录 | `armor_break_enabled`、`armor_core_prompt`、`apply_armor_core` | `data/settings.json` `behavior.armor_break_*` | 必须置于系统提示最底部；`<`/`&` 直接拼入提示词 |
| 对话 | 换字/换装/场景切换/严格意图 | 对话 | 路由前的 `infer_text_rewrite`/`infer_outfit_switch`；`infer_scene_query`；`prepare_auto_scene` | `app.js`、`app.py` 场景/生图/搜图 | 可能先写角色再回复；场景只允许显式请求 |
| 对话 | AI 导演（情绪/表情/场景） | 自动 | `direct_character_emotion`（第二次 LLM 调用） | `app.js` 应用回复 | 受 `behavior.ai_director` 控制；与主回复/场景/动作交错 |
| 对话 | 搜索（网页资料） | 对话搜索开关 / `###关键词###` | `search_context` → `search_web`（DuckDuckGo/Bing/搜狗） | `sources` 返回前端 | 仅按需触发；搜索词/结果进入提示词 |
| 对话 | 本地/远程工具回退 | 对话自然语言 | `infer_local_file_fallback`、`local_browser_fallback`、`infer_search_click_request`、`infer_bili_video_click_request`、`is_playback_resume_request` | `app.js` 显示结果；服务端直接执行桌面/浏览器动作 | 与模型动作混用，最多 4 轮本地工具循环 |
| 积木 | 事件/动作/逻辑/状态/侦测编辑与运行 | 高级模式 | `ADVANCED_BLOCK_TYPES`、`normalize_advanced_blocks`、`run_advanced_program`、`advanced_capture_understanding` | `advanced.js` 编辑器/运行日志；状态写回 `character.advanced.state` | 18 种积木、8 种条件、3 种事件；动作有真实副作用 |
| 导演/舞台 | 表情差分、背景、场景图、服装切换 | 舞台/对话 | `parse_character_reply`、`prepare_auto_scene`、`generate_scene_background` | `app.js` 应用场景/图片；`static/assets/backgrounds` | 场景生成/搜图回退在请求线程内同步执行 |
| 生图/搜图 | AI 场景图 / 搜图回退 / 图片搜索 | 对话/角色/辅助 | `generate_ai_image`、`search_fallback_background`、`bing_image_search`/`so_image_search`/`safebooru_image_search` | `app.js` 图片选择/背景；`/api/imagegen`、`/api/image-search`、`/api/assist-*`、`/api/image-proxy` | 外部服务多；失败回退链条长；文件写入 `static/assets/backgrounds` 等 |
| 位置 | 定位/地址/地图/附近/天气 | 位置弹窗/对话/地图 | `current_environment`、`nearby_places`、`nearby_landmarks`、`weather_cached`、`tencent_*`、`photon_bbox_query` | `app.js` 地图/列表；`/api/location*`、`/api/places`、`/api/weather`、高德瓦片直连 | 腾讯 LBS/和风/Open-Meteo/高德/Photon 多源回退；无统一 provider 抽象 |
| 小组件 | 翻页闹钟 | 小组件 → 翻页闹钟 | `/api/state`/设置；前端本地 | `app.js`；`poji.alarm`；`AudioContext` | 纯前端；闹钟校验简单 |
| 小组件 | 音频播放器 / 视频播放器 / 仿浏览器 / 井字棋 / 辅助找图 | 小组件菜单 | 音频/视频文件上传、`/api/browser-search`/`/api/browser-fetch`、`assist-search`/`assist-download`、`/api/tictactoe` | `app.js`（除 ttt 走服务端）；iframe/video/audio；`poji.audioPlaylist` | 5 个 widget 的逻辑直接写在 app.js；iframe 无 sandbox |
| 小组件 | MIDI 音乐 | 小组件 → MIDI 音乐 · 编曲 | `MIDI_STYLES`/`MIDI_PRESETS`、`midi_spec_from_text`、`normalize_midi_compose`；无音频服务端 | `midi.js`；WebAudio；`poji.midi.song.v1`/`prefs` | 角色动作 `midi.compose` 等；本地合成不联网 |
| 小组件 | 世界电视台 | 小组件 → 世界电视台 | `tv_catalog`、`tv_find_channel`、`tv_rewrite_manifest`、`tv_proxy_fetch` | `tv.js`；HLS.js；`static/assets/tv/channels.json` | `/api/tv/proxy` 本机代理；SSRF/代理安全边界需加固 |
| 小组件 | 世界电台 | 小组件 → 世界电台 · 搜索 | `radio_catalog`、`radio_search_stations`、`_stream_radio` | `radio.js`；MSE/原生 audio；`static/assets/radio/stations.json`、Radio Browser | 本地 18 台 + 在线目录；`/api/radio/stream` 长连接 |
| 小组件 | SSH 连接 | 小组件 → SSH 连接 | `_SSH_*`、`ssh_connect`/`ssh_run`/`ssh_disconnect` | `ssh.js`；可选 paramiko；`data/ssh_known_hosts.json` | 全局单连接；主机密钥/凭据边界；角色可登录并执行命令 |
| 滤镜 | 8 个内置滤镜 + 上传 JSON/JS/CSS | 滤镜面板 | 无后端；角色/设置只影响默认状态 | `filters.js` + `filters.css`；`poji.filter*`；`examples/filters/` | 自定义代码在页面同源执行；`.fx-vignette` 缺失（见审计） |
| 设置 | 模型/搜索/生图/地图/行为/时间/用户/UI/本地工具 | 设置弹窗 | `DEFAULT_SETTINGS`、`load_settings`、`save_settings_from_client`、`public_settings`、`/api/settings`、`/api/reset-settings`、`/api/test-model` | `data/settings.json`（gitignored）；`app.js` | 6 个密钥路径；空值/`__KEEP__` 保留旧密钥 |
| 本地工具 | 文件读写/搜索/复制移动/删除；桌面键鼠/OCR/打开应用/截图；本地浏览器点击 | 对话工具调用 | `normalize_local_actions`、`execute_local_actions`、`local_tool_path`、`screen_ocr`、`browser_fetch_page`、`desktop_*` | `app.js` 结果面板；`data`/用户文件系统/桌面 | 受 `local_tools` + `behavior.system_control_enabled` 约束；`allow_any_path` 默认 true |
| 系统 | 健康检查/状态/静态文件 | 首页/CI/脚本 | `Handler.do_GET` 静态分支、`/api/health`、`/api/status` | `static/*` | 静态路径使用 `safe_static_path`；无 Host/Origin/CSRF 校验 |
| 系统 | 启动/环境 | `start.bat`、`start.sh`、`app.py` | `main()`（`POJI_PORT`、`POJI_NO_BROWSER`、`POJI_HOST`、`PojiHTTPServer`） | `runtime/` 可选便携 Python | `POJI_HOST` 未写入 README/SECURITY 的监听说明 |

## 3. API 清单（49 个方法-路由分支）

统计口径：`Handler.do_GET` 21 个字面路径分支、`do_POST` 27 个、`do_DELETE` 1 个；路径中的 `<id>` 表示动态段。`{...}` 为查询/表单参数。

### 3.1 GET（`app.py:6155-6349`）

| 路径 | 参数 | 用途 / 返回 | 备注 |
|---|---|---|---|
| `/`、静态文件 | — | `index.html` 及 `static/*` | `safe_static_path` 限定在 `static/` |
| `/api/health` | — | `{ok, desktop_input, ocr, portable_runtime}` | 检查 rapidocr/便携运行时 |
| `/api/state` | — | `{ok, settings(公开), characters[], last_session?}` | 首屏聚合；settings 密钥掩码 |
| `/api/settings` | — | `{ok, settings(公开)}` | 只读 |
| `/api/status` | — | `{chat_model, vision_model, mode}` | mode=real/offline 取决于 chat key |
| `/api/characters` | — | 角色摘要列表 | 读文件，不做完整归一化 |
| `/api/characters/{id}` | — | `{character}` 或 404 | 归一化后的完整角色 |
| `/api/characters/{id}/export` | — | `.poji.json` 附件 | 打包角色引用的素材 |
| `/api/sessions` | — | 会话摘要列表 | 按 mtime |
| `/api/session/last` | — | 最近会话或 `null` | 与 `resume_last` 配合 |
| `/api/session/{id}` | — | 会话 JSON 或 404 | 无所有权校验（本地单用户） |
| `/api/story` | `character_id` | `{story}` Markdown 文本 | 直接读文件 |
| `/api/weather` | `lat,lon,refresh` | `{weather}` | 腾讯/和风/Open-Meteo 回退 |
| `/api/places` | `lat,lon,q,category,limit,radius_m,city,location_label` | 附近地点/搜索结果 | 地图多 provider |
| `/api/tv/proxy` | `url` | 清单/分片字节（含 `ACAO:*`） | 本机代理；`tv_proxy_fetch` |
| `/api/radio/search` | `q,country,tag,limit` | 电台结果 `{stations,source,interpreted,notice}` | 本地 + Radio Browser；5 分钟缓存 |
| `/api/radio/stream` | `url` | 长连接 chunked 音频 | `_stream_radio`；MSE 数据源 |
| `/api/image-proxy` | `url,ref` | 图片字节 | 拒绝私网主机；带 referer |
| `/api/location-search` | `q` | 地点候选 | 腾讯/Photon 等 |
| `/api/location` | `lat,lon` | 逆地理地址/推荐 | 多源回退 |
| `/api/map-image` | `lat,lon` | 静态地图图片 | 高德瓦片 |
| `/api/browser-fetch` | `url` | 改写后的 HTML 页面 | 当前保留原页面脚本，嵌入同源 iframe |

### 3.2 POST（`app.py:6351-6637`）

| 路径 | 参数 | 用途 / 返回 | 备注 |
|---|---|---|---|
| `/api/settings` | 完整/部分 settings | 保存并返回公开 settings | 6 个密钥空值/`__KEEP__` 保留旧值；`deep_merge` |
| `/api/ssh/connect` | host, port, username, auth_method, password/key_text/passphrase, auto_trust, trust_host_key | 连接结果 + 指纹/横幅；或错误码 | 仅本机；角色动作经校验 |
| `/api/ssh/run` | command, timeout | `{ok,stdout,stderr,exit_status,duration_ms,truncated?}` | 单命令 exec；服务端上限 120s，前端传 45s |
| `/api/ssh/disconnect` | — | 断开并返回状态 | 关闭/刷新页面也会调用 |
| `/api/assist-download` | url, ref | 下载到 `static/assets/assist` | 图片辅助抓取 |
| `/api/assist-search` | topic, site_type, limit | 图片搜索/爬取结果 | 多图片来源 |
| `/api/map-location` | lat,lon,label / clear | 保存/清除手动位置 | 写 settings |
| `/api/test-model` | — | 模型连通性测试 | 使用已保存配置；返回文本 |
| `/api/reset-settings` | — | 重置设置但保留 6 个密钥 | 写 settings |
| `/api/imagegen` | prompt 等 | AI 生图 → 回退搜图 | `generate_ai_image` + 背景落盘 |
| `/api/browser-search` | query, location | 搜索结果 | 服务端抓取 |
| `/api/image-search` | query 等 | 图片结果 | 360/Bing/Safebooru 聚合 |
| `/api/scene-image` | scene/prompt 等 | 场景图生成/回退 | 与角色背景关联 |
| `/api/background-url` | url, character_id? | 远程图片落盘为背景 | URL 下载 |
| `/api/upload` | data_url, filename | 图片上传到 `static/assets/uploads` | 大小/类型校验在 `save_data_url` |
| `/api/upload-media` | data_url, kind, filename | 音视频上传到 `static/assets/audio` | 同上 |
| `/api/characters/import` | `.poji.json` 内容 | 导入角色（生成新 id、重写素材） | 忽略包内 id；`version` 未校验 |
| `/api/characters/{id}/backgrounds/init` | — | 追加内置背景库 | 写角色 |
| `/api/characters/{id}` | 完整角色 | 整包保存角色 | `normalize_*` 后写文件 |
| `/api/session/save` | 会话 JSON | 保存会话 | 前端当前不调用；仍公开 |
| `/api/session/delete` | id | 删除会话 | 无确认/无归属校验 |
| `/api/history/clear` | character_id, session_id, all, clear_story | 清理会话/故事 | 可能批量删除 |
| `/api/tictactoe` | board, difficulty, character_first, ... | 角色落子 + 回复 | 内部复用 `handle_chat` 的模型/表演逻辑 |
| `/api/proactive` | kind, track/playlist/video 等 | 主动搭话 | 与聊天并发风险 |
| `/api/advanced/run` | event, message | 手动运行积木，返回运行结果 | 调试/测试入口 |
| `/api/chat` | message, history, character_id, session_id, outfit_id, search, image?, lat/lon, current_scene/emotion/expression, widget_state, dualContext | 主对话（完整动作/场景/会话流程） | 同步阻塞；多轮模型/工具调用 |
| `/api/vision` | 同上 + image | 图片对话 | `handle_chat(vision=True)` |
| `/api/touch` | 同上 + zone | 触摸互动 | `handle_chat(touch=True)` |

### 3.3 DELETE（`app.py:6125-6153`）

| 路径 | 参数 | 用途 | 备注 |
|---|---|---|---|
| `/api/characters/{id}` | — | 删除角色及关联会话/故事 | 至少保留一个角色；直接 unlink |

**API 特征**：全部 `POST` 使用 JSON body，除流式/代理外均为 `200` JSON（部分错误用 400/404/502）；无 `/api/v1` 版本；无鉴权/CSRF/Origin 校验；错误结构不统一（`{ok:false,error}` / 纯文本代理错误）。

## 4. 数据结构清单

### 4.1 设置 `data/settings.json`（`DEFAULT_SETTINGS`：`app.py:51-122`）

顶层 10 节：`models`（`chat{provider,base_url,api_key,model,temperature,max_tokens}`、`vision{base_url,api_key,model,max_tokens}`）、`search`（provider/api_key/endpoint/max_results）、`imagegen`（enabled/character_enabled/base_url/api_key/model）、`crawler`（enabled/license_filter/auto_scene）、`map`（tencent_key/weather_key/weather_host/default_lat/default_lon/default_city/auto_locate/manual_location）、`behavior`（save_history、resume_last、show_inner_os、web_search、search_scope、typing_speed、max_history、memory_mode、custom_rules、armor_break_enabled、armor_break_prompt、ai_director、idle_chat_enabled、idle_chat_seconds、audio_comment_enabled、video_comment_enabled、video_comment_seconds、system_control_enabled、character_widget_control、strict_intent_mode）、`time`（mode/utc_offset）、`user`（name）、`ui`（accent/reduce_motion）、`local_tools`（enabled/root/desktop/allow_any_path）。

- 密钥路径 6 个（`SECRET_PATHS`）：`models.chat.api_key`、`models.vision.api_key`、`search.api_key`、`imagegen.api_key`、`map.tencent_key`、`map.weather_key`。
- 读取：`deep_merge(DEFAULT_SETTINGS, file)`，未知键保留；空文件/损坏文件回退默认值（`read_json` 静默）。
- 写入：临时文件 + `replace`；无锁；`.tmp` 未被 `.gitignore` 覆盖。
- `public_settings`：清空 6 个密钥，附 `_keys_set`、`armor_core_default`。
- `data/settings.example.json` 当前含个人绝对路径（`local_tools.root` 指向作者本机用户目录；审计发现，文档中不复制该路径）。

### 4.2 角色 `data/characters/*.json`

核心字段：`id,name,subtitle,identity,soul,opening,inner_os_style,emotion_default,expressions,expression_labels,outfits,active_outfit,backgrounds,default_background,touch,layout,advanced,created_at,updated_at`。

- `expressions` 是当前 outfit 的镜像（兼容旧调用）；无 `outfits` 时由 `expressions` 迁移为 `default`（`normalize_outfits`：`app.py:321`）。
- `backgrounds[]`：`{id,name,image|css,fit,scale,posX,posY,tags,source_type}`；内置背景库默认 3 个（`DEFAULT_BACKGROUND_LIBRARY`：`app.py:147`），仅在 `POST .../backgrounds/init` 追加。
- `touch[]`：`{id,name,hint}`；`layout`：`{x,y,scale,upper,dual_scale}`；服务端仅透传，前端消费。
- `advanced`：`{enabled,edit_mode,variables{},state{},blocks[]}`；旧卡自动补全（`normalize_advanced`：`app.py:305`）。
- 示例：`xia`、`xiaoyi`、`xiaomajiang`（第三张复用 xia 素材）。
- 写入：`save_character` 归一化后整包写；`updated_at` 自动刷新；无版本号/无 schema 校验/无字段白名单（未知字段保留）。
- 导出包：`{type:"poji-character",version:1,character,assets:{相对路径:{mime,data(base64)}}}`；导入生成 `<name>-<hex4>` 并重写素材路径（`app.py:7282-7333`）。

### 4.3 会话 / 故事

- `data/sessions/<sid>.json`：`{id,character_id,title,created_at,updated_at,messages[]}`；user `{role,content,timestamp}`；assistant 另含 `inner_os,emotion,expression,scene,widget_actions,local_actions,local_results,timestamp`；`title` 取首条消息前 26 字（`app.py:7269`）。
- `data/stories/<cid>.md`：按 `### YYYY-MM-DD HH:MM` 追加 `**你**`/`**角色名**`；`memory_mode=="story"` 时取末尾 5000 字注入提示（`build_system_prompt`）。
- `save_session` 落盘前仅对 `messages` 做 SSH 凭据脱敏；`title` 未脱敏（已知缺陷）。
- 会话为整包覆盖写入，无修订/锁/时间戳冲突检测；多入口并发可丢消息。

### 4.4 高级积木

- 事件 3：`event_chat`（chat_message）、`event_load`（role_loaded）、`event_manual`（manual）。
- 动作 6：`action_open_web`、`action_screenshot`、`action_nearby`、`action_weather`、`action_say`、`action_wait`。
- 逻辑 4：`control_if`、`control_if_else`、`control_repeat`、`control_stop`。
- 状态 5：`state_set`、`state_change`、`state_expression`、`state_scene`、`state_emotion`。
- 条件 8：`always`、`message_contains`、`variable_compare`、`nearby_count`、`weather_contains`、`location_contains`、`result_contains`、`target_is`（支持 `logic:and/or`、`not`、`second`）。
- 限制：嵌套 8、单层 200、重复 1–20、等待 0–5s、总步数 160（`app.py:5528`）；`action_say` ≤1200、`open_web.target` ≤800 等。
- 运行时把变量写回 `character.advanced.state`（`app.py:5932-5935`）；`advanced_interpolate` 支持 `{{message}}`，可能把聊天凭据写入角色卡（已知风险）。
- 前端动作/积木词汇在 `advanced.js` 的 `ACTIONS/STATES/SENSING`、`createBlock`、`blockFields`、`renderBlock`、`applyAdvancedUiActions` 多处重复定义。

### 4.5 滤镜

- 内置 8 个：`crt/film/vcd/fresh/cyber/mono/warm/dream`（`filters.js:19-52`）。
- 自定义格式：`.json`（`id,name,tag,description,author,version,filter,css,overlayHtml,js`）、`.js`（函数体 + return 对象，`filter/mount/unmount` + `ctx` API）、`.css`（`.stage.pf-custom`、`.fx-*`、`--pf-i`）；上限 256KB、最多 40 个。
- 存储：`poji.filter`、`poji.filter.custom`（localStorage）。
- overlay DOM：`filters.js:120-140` 创建 `.fx-layer` 列表，**缺少 `.fx-vignette`**，但 `filters.css`、`FILTERS.md` 与示例均依赖它 → 内置滤镜暗角与自定义滤镜暗角契约失效（审计发现）。
- 自定义 JS/CSS/HTML 通过 `new Function` 与 `innerHTML` 在页面同源执行，无沙箱。

### 4.6 小组件/目录/本地存储

- TV：`static/assets/tv/channels.json` — 30 频道/24 国家，`{id,name,aliases,country,country_name,flag,language,category,urls[]}`。
- 电台：`static/assets/radio/stations.json` — 18 精选/12 国家 + 60 国家元数据 + 27 标签；`{countries[],tags[],stations[{id,name,aliases,country,language,codec,bitrate,tags[],url,homepage,desc}]}`。
- MIDI 常量：13 风格、27 预设、12 根音、6 调式；角色动作 `midi` 白名单；与前端 `midi.js` 中 `PRESETS/STYLES` 双份维护（需一致性测试）。
- SSH：`data/ssh_known_hosts.json` = `{ "host:port": {fingerprint,algorithm,first_seen,last_seen} }`；全局 `_SSH_CLIENT/_SSH_INFO/_SSH_LAST` + `_SSH_LOCK`。
- localStorage 键 12 个：`poji.character`、`poji.scene.<characterId>`、`poji.dual`、`poji.widgetGeometry`、`poji.alarm`、`poji.audioPlaylist`、`poji.dialogueDisplay`、`poji.filter`、`poji.filter.custom`、`poji.midi.song.v1`、`poji.midi.prefs.v1`、`poji.ssh.form`（仅 host/port/username/auth_method）。
- 其他运行期数据：`static/assets/backgrounds/`（生成图）、`static/assets/uploads/`、`static/assets/audio/`、`static/assets/assist/`、`static/assets/characters/<id>/`、`static/assets/screenshots/`；日志 `data/*.log`。

## 5. 模块依赖图

### 5.1 后端（Python）

```mermaid
flowchart TD
  ENTRY["app.py: main()"] --> SERVER["PojiHTTPServer / Handler"]
  SERVER --> ROUTES["49 route branches (GET/POST/DELETE)"]
  ROUTES --> CHAT["handle_chat / handle_proactive / handle_tictactoe"]
  ROUTES --> ADVHTTP["handle_advanced_run"]
  ROUTES --> CRUD["characters / sessions / settings / uploads"]
  ROUTES --> PROXY["tv proxy / radio search+stream / image proxy / browser-fetch"]
  ROUTES --> SSHR["ssh_connect / ssh_run / ssh_disconnect"]
  CHAT --> PROMPT["build_system_prompt + widget/local/assist/history blocks"]
  CHAT --> DIRECTOR["direct_character_emotion (LLM call)"]
  CHAT --> ADV["run_advanced_program"]
  CHAT --> LOCAL["execute_local_actions (file/desktop/map/assist)"]
  CHAT --> SEARCH["search_context / search_web"]
  CHAT --> ENV["current_environment / weather / nearby"]
  CHAT --> SCENE["prepare_auto_scene / generate_ai_image / image search"]
  CHAT --> LLM["chat_completion / http_json"]
  CHAT --> STORE["load/save character, session, story"]
  ADV --> TOOLS["open_web/screenshot/nearby/weather/state"]
  LOCAL --> FS["filesystem (local_tool_path)"]
  LOCAL --> DESK["pyautogui / subprocess / OCR (optional)"]
  LOCAL --> MAP["map providers"]
  PROXY --> NET["urllib/ssl/socket -> TV/radio/Radio Browser/images"]
  SSHR --> PM["paramiko (optional)"]
  SCENE --> NET
  SEARCH --> NET
  ENV --> NET
  SERVER --> STORE
  SERVER --> STATIC["static/* (safe_static_path)"]
  CRUD --> STORE
  CRUD --> IMGCRAWL["image_crawler.py"]
  STORE --> DATA["data/ (JSON/MD) + static/assets"]
  APPIMG["image_crawler.py"] --> NET
```

依赖特征：`app.py` 是唯一的 Python 组合根；没有 Python 模块间循环，但存在**逻辑环**（`handle_chat` → 场景生图/搜索/工具 → 提示词/动作 → `handle_chat` 的后续轮次；`run_advanced_program` → 状态写回 → 下次 `handle_chat`）。`image_crawler.py` 被 `app.py` 单向依赖。运行时可选依赖：`paramiko`、`pyautogui`、`pyperclip`、`rapidocr_onnxruntime`；无强制第三方依赖。

### 5.2 前端（classic scripts + DOM/全局）

```mermaid
flowchart LR
  HTML["index.html (517 IDs, 10 widgets)"] --> APP["app.js (state/$/$$ + top-level window functions)"]
  HTML --> ADV["advanced.js"]
  HTML --> FIL["filters.js"]
  HTML --> HLS["vendor/hls.min.js"]
  HTML --> MIDI["midi.js"]
  HTML --> TV["tv.js"]
  HTML --> RADIO["radio.js"]
  HTML --> SSH["ssh.js"]
  APP <-->|window.Poji* + shared state/DOM| ADV
  APP <-->|toast/switchPage/state| FIL
  APP <-->|browserSearch/sendMessage/toast| MIDI
  APP <-->|browserSearch/toast/DOM| TV
  APP <-->|sendMessage/toast| RADIO
  APP <-->|toast/openWidget| SSH
  APP -->|fetch| API[(/api/*)]
  ADV -->|fetch + mutates state| API
  FIL -->|localStorage; new Function; DOM| LS[(localStorage)]
  MIDI -->|WebAudio; localStorage; fetch? no| LS
  TV -->|HLS.js + /api/tv/proxy| API
  RADIO -->|/api/radio/search + stream + MSE| API
  SSH -->|/api/ssh/* + localStorage form| API
  HLS --> TV
  WIDGETS["audio/video/browser/ttt/assist"] -->|inline in app.js| APP
```

前端依赖特征：
- 加载顺序硬编码：`app.js → advanced.js → filters.js → hls.min.js → midi.js → tv.js → radio.js → ssh.js`；`app.js` 在 `DOMContentLoaded` 才初始化模块，顶层函数成为 `window.*`。
- `advanced.js` 直接读写 `app.js` 的全局 `state`/DOM；`filters.js` 用局部 `state` 遮蔽全局但调用 app 的 `toast/switchPage`；widget 模块通过 `window.sendMessage/toast/openWidget` 回连 app；app 通过 `window.Poji*` 调用模块 → 双向/环状耦合。
- 517 个静态 ID、101 个 `data-*`；`#stage` 的 class/CSS 变量由 app/advanced/filters 共写；所有 CSS 全局生效。
- 无状态管理/路由/组件抽象；无构建与模块系统；无自动化前端测试。

### 5.3 数据与外部依赖

```mermaid
flowchart LR
  BROWSER["Browser localStorage (12 keys)"] --- FRONT["frontend"]
  FRONT --> API["app.py HTTP"]
  API --> FILES["data/settings.json, characters, sessions, stories, ssh_known_hosts, logs"]
  API --> ASSETS["static/assets/{characters,backgrounds,tv,radio,uploads,audio,assist}"]
  API --> LLM["OpenAI-compatible chat/vision API"]
  API --> IMGGEN["OpenAI Images-compatible service"]
  API --> SEARCH["DuckDuckGo / Bing / 搜狗 / image sources"]
  API --> MAP["腾讯 LBS / 和风 / Open-Meteo / 高德 / Photon"]
  API --> STREAMS["TV HLS / Radio streams / Radio Browser"]
  API --> SSH["SSH servers (paramiko)"]
  API --> DESKTOP["Local filesystem / desktop / OCR / local browser"]
```

**外部/可选依赖**：`hls.min.js`（本地打包，Apache-2.0）；`paramiko` + 传递依赖（LGPL-2.1 等，未打包）；`pyautogui`/`pyperclip`/`rapidocr_onnxruntime`（可选本地工具）；外部 HTTP 服务与直播源。`requirements.txt` 只有下限版本，无 hash/lock。

## 6. 关键运行时流程

### 6.1 `/api/chat`（`app.py:6885-7280`）

1. 读 settings / 角色 / 历史 / 当前 scene、emotion、expression、widget_state；应用 `outfit_id`。
2. 严格意图：`infer_text_rewrite` / `infer_outfit_switch`（可能先保存角色）；`infer_scene_query` 延后处理。
3. 可选搜索（`search` 开关或 `###...###`）→ `search_context`；`current_environment`（时间/位置/天气）。
4. 若角色 `advanced.enabled` 且非换字/触摸：`run_advanced_program("chat_message", ...)`；状态变化立即 `save_character`。
5. 组装 prompt extras：advanced context → 当前服装 → 换字/换装说明 → `widget_prompt_block` → `local_prompt_block` → `assist_prompt_block` → `local_history_block` → 行为理解；`build_system_prompt` 在最后追加 armor。
6. 构造 messages（system + 历史截断 `max_history` + 本轮/图片/触摸）。
7. 调用模型（chat 或 vision）。
8. `parse_character_reply` 解析 JSON/DSML/兼容格式；本地工具：预览 `local_actions`，执行确定性 fallback（文件写入、本地浏览器、B 站/搜索点击、播放恢复、assist）；必要时带工具结果再次调用模型（最多 4 轮）。
9. 若 `advanced_result`：合并 logs/UI actions 到响应。
10. AI 导演（可选）：`direct_character_emotion` 覆盖 emotion/expression/背景。
11. 组件动作：`normalize_widget_actions` + `infer_widget_actions` + 凭据过滤 + `merge_widget_actions`（显式覆盖）；`character_widget_control` 开关。
12. 表情显式请求、场景显式请求（`prepare_auto_scene`，可能生图/搜图/写背景）、服装结果。
13. 组装 sources/session_id/timestamp；保存 session（可选）、追加 story（可选）；返回 JSON。

**观察**：单次请求最多 0–4 次本地工具后续模型调用 + 1 次导演 LLM + 可能的生图/搜图/搜索/天气/地图/积木工具调用；同步阻塞，没有请求取消/超时联动；任何一段失败都可能以不同层级静默回退。

### 6.2 小组件动作

- 前端 `getWidgetState()`（app.js:1994）收集 audio/video/clock/browser/ttc/assist/midi/tv/radio/ssh → 随 `/api/chat` 发送。
- 模型返回 `widget_actions` + `infer_widget_actions` 显式回退 → 规范化/合并（最多 5 项）→ 前端 `applyWidgetActions` 逐项执行（`openWidget` → 各模块 `applyAction`，或 app 内 audio/video/clock/browser 分支）。
- 模块自行维护状态/媒体/定时器；`closeWidget` 只对 midi/tv/radio/ssh 调 `stop`。

### 6.3 高级积木

- 前端编辑 `block` 树，整包保存到角色 `advanced.blocks`；角色加载时 `normalize_advanced_blocks` 清洗；`/api/chat` 触发 `chat_message`，`/api/advanced/run` 手动触发。
- `run_advanced_program` 在服务端递归执行：条件/变量/循环/停止 + 真实动作（开网页、OCR 截图、附近、天气、独白）；动作结果进入提示词上下文与 `local_results`；变量写回 `advanced.state`。
- 事件触发与状态写回不经过统一事务/锁。

### 6.4 本地工具

- 模型 `local_actions`（`normalize_local_actions` 白名单：file/desktop/map/assist，最多 5 项）→ `execute_local_actions` 同步执行 → 结果回传模型（多轮）→ 前端显示。
- 文件根目录 `local_tools.root`；`allow_any_path` 默认 true 时可直接访问任意本机路径；`system_control_enabled`/`local_tools.desktop` 控制桌面动作；`assist` 不受 `local_tools.enabled` 限制（只受其独立条件）。
- 本地浏览器点击/播放恢复/B 站首条视频/搜索首条结果有独立确定性分支（`infer_*`）。

### 6.5 滤镜

- 页面启动读取 `poji.filter` + `poji.filter.custom`；内置/自定义滤镜创建 `#filterFx` overlay；自定义 JS 通过 `new Function` 执行，CSS 写入 `<style>`，HTML 写入 `innerHTML`；点击/拖拽/存储监听常驻。
- 无后端参与；角色/场景与滤镜仅通过 DOM 层叠加。

### 6.6 SSH / TV / 电台

- SSH：`ssh.js` 表单 → `/api/ssh/connect`（paramiko、主机指纹策略、凭据）→ `/api/ssh/run`（exec 通道、线程读取、超时）→ `/api/ssh/disconnect`；角色 `ssh.connect/run` 走同一接口；关闭/刷新页面触发 disconnect。
- TV：`tv.js` 取目录 → `/api/tv/proxy` 获取重写后的 HLS 清单/分片 → HLS.js（或原生 video 直连）；`tv.tune/next/prev` 来自角色。
- 电台：`radio.js` 取本地目录 / `/api/radio/search` → `/api/radio/stream` → MSE append（或原生 audio）；`radio.search/next/prev` 来自角色。
