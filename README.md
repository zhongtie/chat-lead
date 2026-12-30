# 聊天线索研判台

面向**公安办案线索发现**场景的本地工具：导入群聊文本记录，按“群组ID → 用户ID”隔离切分分析窗口，调用内网大模型逐窗口研判，输出带**原文引用**的可疑线索，由办案人员复核并导出线索报告。

- 单机、零第三方依赖：只用 Python 标准库 + SQLite，整个目录拷进内网即可运行
- 原始数据不出本机，除研判请求发给内网模型接口外，不访问任何外部服务
- 模型接入不写死厂商：内置混元、通义千问，可继续追加任意 OpenAI 兼容或 Anthropic 兼容接口
- 每条线索强制校验引用：模型给出的 `quote` 必须在窗口原文中逐字存在，否则剔除并计数
- 分析口径严格隔离：**按 `group_id` 分群组，群组内再按 `user_id` 分别成窗、分别研判、分别统计**，同一用户在不同群组互不混用
- 自动生成：导入模板下载、导入留痕（SHA-256）、原文检索、实体抽取、人员研判、线索报告导出（可打印为 PDF）

## 目录结构

```
chat-lead/
├─ app/
│  ├─ server.py      HTTP 服务与接口（标准库 ThreadingHTTPServer）
│  ├─ pipeline.py    按群组×用户切窗口、模型研判、证据校验、人员研判、演示规则
│  ├─ llm.py         模型客户端（OpenAI /chat/completions 与 Anthropic /messages）
│  ├─ prompts.py     风险标签体系与提示词
│  ├─ parsers.py     TXT / CSV / TSV / JSON 解析（含 group_id、user_id）
│  ├─ entities.py    手机号、银行卡、身份证、虚拟币地址、QQ、微信号、链接
│  ├─ store.py       SQLite 表结构与旧库自动迁移
│  └─ config.py      配置读写（config.json，模型列表可增删）
├─ web/              前端页面（原生 JS + CSS，无 CDN 依赖）
├─ sample_data/      合成的演示聊天记录（全部虚构，带 group_id / user_id）
├─ tests/            冒烟测试、模拟模型接口、真实链路测试
├─ config.json       首次在页面保存设置时生成
└─ data/lead.db      首次启动时自动生成
```

## 启动

需要 Python 3.8 及以上，无需 `pip install` 任何东西。

```bash
python app/server.py --port 8765
```

浏览器打开 `http://127.0.0.1:8765` 。Windows 下也可双击 `start.bat`（仅本机访问）。导入、生成窗口、研判、人员研判、删除批次、模型连接测试等任务的执行过程会实时打印在服务控制台，同时追加记录到 `data/app.log`。

## 内网部署

整包只有纯文本源码、无第三方依赖、前端无 CDN，拷进内网即可运行。按下面顺序操作：

1. **准备 Python**：目标机器装有 Python 3.8+（64 位）即可，不需要联网装任何包。机器没有 Python 时，提前在外网下载官方 Windows 离线安装包（`python-3.x.x-amd64.exe`）或用 embeddable 包（`python-3.x.x-embed-amd64.zip`）拷入内网。
2. **拷贝程序**：解压 `chat-lead-intranet.zip` 到固定目录，如 `D:\chat-lead`（避免放在 `C:\Program Files` 等需要管理员权限的目录）。目录内 `data\` 和 `config.json` 会在首次使用后生成。
3. **启动**，按使用范围二选一：
   - 只在本机用：双击 `start.bat`，或 `python app\server.py --port 8765`（只监听 `127.0.0.1`）。
   - 内网其他机器也要访问：双击 `start-intranet.bat`，或 `python app\server.py --host 0.0.0.0 --port 8765`。启动窗口会打印本机所有可访问地址（`http://内网IP:8765`）。
4. **放行防火墙**：首次启动时 Windows 会弹出安全警报，勾选“专用网络”并允许访问；若没有弹窗或仍打不开，以管理员身份执行（只放行本网段，可把 `localsubnet` 换成具体 IP 段如 `10.10.0.0/16`）：
   ```bat
   netsh advfirewall firewall add rule name="chat-lead 8765" dir=in action=allow protocol=TCP localport=8765 remoteip=localsubnet
   ```
5. **浏览器打开**：用 Edge / Chrome 等现代浏览器访问 `http://127.0.0.1:8765` 或 `http://内网IP:8765`（不支持 IE）。
6. **接通模型**：打开“模型设置”，取消“演示模式”，填写内网模型的 `base_url`、模型名、API Key，点“保存”后点“测试连接”。若提示连接失败，先在目标机器上确认到模型地址的网络可达（`curl http://模型地址/v1/models` 或用浏览器打开）；机器上若设了 `HTTP_PROXY`/`HTTPS_PROXY` 环境变量，需把内网模型域名/IP 加入 `NO_PROXY`。
7. **上线前自检**：先把 `sample_data\示例_群聊导出.csv` 在演示模式下导入一遍，确认导入、窗口、线索、人员研判、导出报告都正常；`python tests\smoke_test.py` 可做端到端自检（会向库中写入测试批次，请在导入正式数据前运行，或先备份 `data` 目录）。
8. **端口冲突**：若提示端口被占用，换端口即可，如 `python app\server.py --host 0.0.0.0 --port 8790`，其他机器访问地址同步换端口。
9. **数据与迁移**：所有数据只在 `data\lead.db`、`config.json` 和前端静态文件里。停止服务后拷贝整个目录即可备份或换机；旧版本留下的 `data\lead.db` 直接放回去，首次启动会自动补列并按原群名/发送人回填 ID（旧版本生成的窗口会作废并提示重跑）。
10. **访问控制**：本工具没有登录鉴权，任何能访问该 `IP:8765` 的内网终端都能打开页面、查看全部数据并调用接口。建议只在本机用就保持 `127.0.0.1`；确需多人访问时用防火墙把来源限制到具体 IP/网段、部署在办案专用终端或独立网段；数据盘启用 BitLocker/EFS；`config.json` 中 API Key 为明文，注意目录权限，不要放到共享盘上多机同时写。

## 首次使用流程

1. **下载导入模板**（数据导入页顶部有 CSV / JSON / TXT 三个按钮），按模板整理待导入数据。
2. **演示模式**默认开启（右上角有“演示模式”标记）：用关键词规则生成示例结果，用来先熟悉“导入 → 生成窗口 → 开始研判 → 看线索 → 人员研判 → 导出报告”的完整流程。
3. 到 **模型设置** 取消勾选“演示模式”，填写内网模型地址、模型名、API Key，保存后点“测试连接”。
4. 回到 **数据导入**，导入正式聊天记录，生成窗口，开始研判。

仓库里自带的 `sample_data/示例_群聊导出.csv` 已经导入为一个演示批次，可直接查看效果。

## 导入模板与数据格式

模板字段固定为 6 列，其中 `group_id`、`user_id` 是分析主键：

| 字段 | 含义 | 说明 |
|---|---|---|
| `group_id` | 群组ID | 分析隔离的第一层：同 ID 视为同一群组；缺失时退回用群名称代替并在预览中提示 |
| `group_name` | 群名称 | 仅用于展示，可空（空则显示 group_id） |
| `user_id` | 用户ID | 分析隔离的第二层：同一 group_id 内按 user_id 分别分析；缺失时退回用发送人名称代替并提示 |
| `sender` | 发送人昵称/显示名 | 仅用于展示，可空（空则显示 user_id） |
| `ts` | 消息时间 | `YYYY-MM-DD HH:MM:SS`，也兼容 `YYYY/MM/DD`、中文日期、10/13 位时间戳 |
| `content` | 消息内容 | 必填 |

三种模板格式任选其一（页面上直接下载）：

- **CSV**：UTF-8 带 BOM，Excel 可直接打开编辑；表头 `group_id,group_name,user_id,sender,ts,content,phone,region`（`phone` 用户关联手机、`region` 所属区域为可选用户属性，供展示与筛选；字段别名如 手机/手机号/所属区域/地区 也能识别）
- **JSON**：对象数组，键名同上；也兼容 `{messages:[...]}` 等包装，及 `groupId/gid/群号`、`userId/uid/账号` 等常见别名
- **TXT**：
  ```
  群组ID：g001
  群名称：星河兼职福利群
  2025-03-01 09:01:00 [u001] 客服小雅: 内容
  ```
  `[u001]` 为用户ID；也兼容旧写法 `2025-03-01 09:01:00 客服小雅: 内容`（此时 user_id 退回为昵称）与 `群聊：xxx` 切换群组

导入前会先**解析预览**：识别格式、消息数、群组列表（含群组ID、成员数）、未识别行、字段缺失告警，确认后才入库；原始文件 SHA-256 记入批次信息。批次列表操作列可**删除批次**：连带删除该批次的消息、窗口、线索、人员研判与任务记录，删除后“线索工作台”“原文检索”的批次下拉同步移除。用户属性“用户关联手机 / 所属区域”随消息入库，展示在线索详情、成员列表、人员研判、原文检索与导出报告中，并可按“所属区域”筛选线索。

## 群组 / 用户隔离口径

- 数据库消息表同时保存 `group_id`、`group_name`、`user_id`、`sender`，名称只作展示。
- **切窗口**：按 `(group_id, user_id)` 分组，每个窗口只包含“某一个群组内某一个用户本人”的消息；同一群内不同用户各自成窗，同一用户在不同群组也各自成窗。
- **研判**：每个窗口独立调用模型，提示词明确告知“群组ID + 用户ID + 仅该用户本人的消息”，模型只评价该用户，不得涉及他人或其他群。同一时刻只运行一个研判任务；点“停止研判”可中止（进行中的窗口跑完即停，已研判窗口保留，重新“开始研判”默认续跑剩余窗口，勾选“强制重跑”则全部重跑）。
- **证据校验**：只在该窗口（同一群、同一用户）的原文中核对引用，跨群/跨用户的消息不可能被引用成功。
- **统计与筛选**：群组列表、成员列表、线索统计、实体统计、原文检索、导出报告均按 `group_id`（必要时再按 `user_id`）聚合，不跨群跨用户合并。
- **人员研判**：针对某个群组内的某位成员生成个人研判（风险等级、角色初判、行为模式、证据强度、时间线、核查建议），不混入其他群组或其他成员信息。
- 演示数据中特意安排了同一用户 `u032`（跑分-阿坤）同时出现在“资源对接群 g004”（有涉跑分/收卡线索）与正常群“老乡互助群 g005”（无线索），可用来直观核对隔离效果。

> 旧版本数据库在首次启动时会自动迁移：补 `group_id`/`user_id` 列（按原群名/发送人回填），旧版本生成的窗口与线索会被清空（旧窗口缺成员消息清单，按群混合的旧口径也不再适用），并在批次上提示“请重新生成窗口并研判”。

## 模型接入

`providers` 是一个可自由增删的字典，默认内置 `hy`（腾讯混元）与 `qwen`（通义千问）。在“模型设置”页可以：

- 修改已有模型的显示名称、接口协议、`base_url`、模型名、API Key（留空保存表示不修改已有 Key；但接口地址换成不同来源〔协议/主机/端口变化〕后旧 Key 不再沿用，需重新填写，避免密钥被发往新地址）；
- 点“按预设添加”（DeepSeek、智谱 GLM、Ollama、vLLM、Anthropic 兼容网关）或“添加空白配置”，新增任意模型；
- 点卡片右上角“移除”删除模型（至少保留一个）；
- “当前使用的模型”下拉框选择默认研判模型，研判时也可临时切换。

`config.json` 结构示例：

```json
{
  "mock": false,
  "active": "hy",
  "providers": {
    "hy":       { "label": "腾讯混元", "api_style": "openai", "base_url": "http://内网地址/v1", "api_key": "xxx", "model": "hunyuan-turbos-latest" },
    "qwen":     { "label": "通义千问", "api_style": "openai", "base_url": "http://内网地址/v1", "api_key": "xxx", "model": "qwen-plus" },
    "deepseek": { "label": "DeepSeek", "api_style": "openai", "base_url": "http://内网地址/v1", "api_key": "xxx", "model": "deepseek-chat" },
    "claude":   { "label": "Claude 网关", "api_style": "anthropic", "base_url": "http://内网地址", "api_key": "xxx", "model": "claude-sonnet-4-20250514" }
  }
}
```

- `api_style: "openai"`（默认）：请求 `base_url + /chat/completions`（已以该路径结尾则原样使用），标准 `model / messages / temperature / max_tokens / stream:false`。
- `api_style: "anthropic"`：请求 `base_url + /messages`（`base_url` 已以 `/v1` 结尾则拼 `/v1/messages`），请求头 `x-api-key` + `anthropic-version`，system 单独字段。
- 模型标识 `key` 需以小写字母开头，仅含小写字母、数字、`-`、`_`，长度 2–24；非法 key 会被拒绝。
- 模型输出被要求“只输出 JSON”，代码会自动剥离 ```` ```json ```` 围栏并截取第一个完整 JSON 对象；解析失败会自动重试一次。建议在模型侧关闭“深度思考/联网”，避免额外文本干扰。
- 若遇到非上述两种协议的专有网关，只需在 `app/llm.py` 的 `_build_request` / `_parse_response` 里加一个分支，其余代码不用动。

## 研判机制

1. **切窗口**：在同一个 `(group_id, user_id)` 内按时间排序，累计字符超过 `window_chars`（默认 2600）或沉默超过 `gap_minutes`（默认 30）就切一段，每段作为一个独立请求；消息编号 `[#123]` 随原文一起送给模型。
2. **模型研判**：按提示词输出 JSON（是否有风险、标签、严重程度、置信度、理由、行为要素、证据引用、参考法条、核查建议、角色初判）。标签清单在 `app/prompts.py` 的 `LABELS` 中，可直接增删改。
3. **证据校验（关键）**：
   - 引用的 `msg_id` 在窗口内、且 `quote` 是原文的连续子串 → 通过；
   - 编号写错但原文能匹配 → 自动改回正确编号；
   - 轻微改写（相似度 ≥ 0.8）→ 保留但标“近似引用”，界面提示人工比对；
   - 找不到原文 → 剔除该引用并计数，写入窗口备注；一条线索全部引用被剔除则整条丢弃。
4. **人员研判**：选定群组与成员后，基于该成员在该群内的发言统计与线索，生成个人概述、风险等级、角色初判、行为模式、证据强度、时间线、下一步建议。
5. **人工复核**：每条线索可标“确认线索 / 误报 / 待查 + 意见”，报告里会体现审核状态。
6. **演示模式**：不调用模型，按该用户本人消息的关键词命中生成线索，并对“受骗/投诉口吻”的发言降为低风险、标注疑似受害方，便于区分嫌疑人与受害人（仅用于跑通流程，正式使用请接真实模型）。

## 常用参数（模型设置页）

| 参数 | 默认 | 说明 |
|---|---|---|
| 每窗口字符上限 | 2600 | 越大上下文越全、请求越长 |
| 沉默切分间隔 | 30 分钟 | 隔了很久再冒出一句，按新窗口处理 |
| 并发请求数 | 4 | 建议从 2–4 开始，按内网网关限速调整 |
| max_tokens | 3000 | 单次输出上限，太小会截断 JSON（截断会报错并计入失败窗口） |
| 单次超时 | 120 秒 | 429/5xx/超时会自动重试 2 次 |
| temperature | 0 | 研判类任务保持 0 |

几万条纯文本按“群组×用户”切分后窗口数会明显多于按群切分（单人发言少的用户各占一个窗口）；建议先用一小批（几百条）试跑，观察窗口数量与耗时，再调整 `window_chars` / `gap_minutes` / 并发数。失败窗口会留有记录，重新点“开始研判”只补跑未完成的窗口。

## 主要接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/import/template?format=csv\|json\|txt` | 下载导入模板 |
| POST | `/api/import/preview?filename=` | 解析预览（不落库） |
| POST | `/api/import/commit?filename=&name=` | 确认导入 |
| GET | `/api/batches/{id}/groups` | 按 group_id 的群组概况 |
| GET | `/api/batches/{id}/members?group_id=` | 某群组内按 user_id 的成员概况 |
| POST | `/api/batches/{id}/build-windows` | 按群组×用户生成分析窗口 |
| POST | `/api/batches/{id}/delete` | 删除批次（连带消息/窗口/线索/人员研判/任务记录） |
| POST | `/api/analyze` | 开始研判（可传 provider、force） |
| POST | `/api/analyze/stop` | 停止研判（batch_id；进行中的窗口跑完即停，已研判窗口保留） |
| GET | `/api/findings?batch_id=&group_id=&user_id=&label=&review=&severity=` | 线索列表与范围内统计 |
| GET | `/api/findings/{id}/context` | 线索上下文（仅该群该用户消息） |
| POST | `/api/findings/{id}/review` | 人工审核 |
| GET/POST | `/api/user-report` | 读取/生成人员研判（batch_id + group_id + user_id） |
| GET | `/api/messages?batch_id=&group_id=&user_id=&q=` | 原文检索 |
| GET | `/api/entities?batch_id=&group_id=&user_id=` | 实体聚合 |
| GET/POST | `/api/config` | 读写配置（含 provider 增删） |
| POST | `/api/config/test` | 测试连接（可带未保存的 provider_cfg） |
| GET | `/api/export?batch_id=` | 导出 HTML 线索报告 |

## 测试

```bash
python app/server.py --port 8765        # 终端 1
python tests/smoke_test.py              # 终端 2：模板下载、演示模式全流程、隔离校验
python tests/fake_llm_server.py 8899    # 终端 3：假模型接口（同时支持 OpenAI 与 Anthropic 协议）
python tests/real_path_test.py          # 终端 2：自定义模型接入、两种协议、真实链路与证据校验
```

- `smoke_test.py` 会校验：CSV/JSON/TXT 三种模板均可被解析器无告警读回；所有窗口的原文行只属于同一个 `(group_id, user_id)`；统计随群组/成员筛选收敛；同一用户 `u032` 在 g004 有线索、在 g005 无线索；按群/按用户检索不串数据。
- `real_path_test.py` 会让假模型故意返回一条真实引用和一条编造的引用，验证编造的引用被剔除；同时验证追加自定义 provider、OpenAI 与 Anthropic 两种协议、API Key 留空保存不丢失、非法模型标识被拒绝。

## 使用边界

- 本工具只做**线索发现**，输出的标签、法条、角色均为线索参考，不构成法律认定；每条线索必须由办案人员核对原文后再作判断。
- 来源数据的获取应有合法依据并履行相应审批；原始证据的提取、封存、校验请按电子数据取证规范另行操作（本工具不替代原始存储介质与完整性校验流程）。
- 模型调用会发生在内网网关侧，请确认所选模型/接口的部署位置符合数据不出域的要求；API Key 仅保存在本机 `config.json`。
- 模型可能漏报、误报，黑话变形也可能绕过；重要案件建议用两个模型分别跑一遍，对差异线索人工重点核对。

## 后续可扩展

- 双模型交叉复核（同一窗口用两个模型分别研判，标注结论差异）
- 同一用户在多个群组的行为并案视图（人工确认后关联，不自动合并统计）
- 线索去重与跨窗口合并（同一话术在多个群出现时合并展示）
- 关键词黑话词库可视化维护
- 导出 Word/PDF 版式报告
