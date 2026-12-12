# 上线后待办 · 操作手册

日期：2026-12-02
基线：commit `5fa0c93` / tag `v0.9.1-placeholder-cleanup`
自动回复已开闸；冷邮件群发仍关闭（`EMAIL_AUTO_SEND_ENABLED=false`）。

每一条都标注了「谁来做」和「怎么验」。凡是需要业务判断的，我都给出了
推荐做法和理由，但最终由人拍板。

---

## 0. 先说一个刚查出来的真问题（不是待办，是已发生的）

### 真实客户收到过带占位符的邮件

- 对象：`info@discountspaequipment.com`（Discount Spa Equipment）
- 邮件：Sent ID 28，2026-12-01 发出
- 正文结尾：

```
Best regards,
[Your Name]
[Your Title]
Healcity
[Phone Number]
[Email Address]
```

- 根因：`email_craft_agent` 让 LLM 自己写签名，LLM 沿用了训练语料里的
  `[Your Name]` 写法；16 个 locale 的 `salutation` 模板本身就带方括号，
  进一步诱导模型照抄。创建 sequence 时正文原样入库，发送时也原样发出，
  中间没有任何关口。

**已修（双层）**：

- 出口：`emailing/body_cleanup.py` 在 `email_sender` 里清洗。sender 是所有
  外发路径的唯一关口，没有邮件能绕过。
  - 只填我们有的事实（团队名 + 发送地址）
  - 人名 / 头衔 / 电话一律不编造——缺什么删什么，不留半截句子
  - 正文中间的占位符整行删除
  - 清理动作记 warning 日志
- 源头：prompt 明确禁止方括号占位符；16 个 locale 的 `salutation` 改用
  `{Name}` 语法。

**已清理**：待发队列里的 step2/step3（排程 12-04 / 12-08）已净化。
已发送的历史邮件保持原样（审计记录，不该改）。

**剩下要人决定的**：要不要给 Discount Spa Equipment 补一封解释邮件。

我的建议：**不补**。理由：

1. step2 主题是 "Healcity Ionic Foot Spa Products - Complete Kits for
   Wellness Distributors"——是新品展示，不是重发上一封，重复道歉反而
   显得慌乱
2. 12-04 是工作日、距 step1 隔 3 天，是正常跟进节奏
3. 主动承认「我们的上一封邮件格式有误」会把自己标记成不专业的供应商
4. 那封邮件的其他内容（产品、MOQ、CTA）本身是正常的，客户大概率会跟着
   内容判断而不是格式

如果决定补，建议**不提占位符**，而是当作 step2 的一部分自然带过。

---

## 1. Cal.com 品牌 —— 必须你亲自做（API 做不到）

### 现状

| 项 | 值 |
|---|---|
| username | `tom-li-xzuzvn` |
| 账号邮箱 | `litom914295@gmail.com` |
| 账号名 | `tom li` |
| 预约页 | https://cal.com/tom-li-xzuzvn/somwyn-intro |
| event type | 8136029 |
| schedule | 2473130（周一至周五 09:00–17:00 Asia/Shanghai） |

**客户在预约页会看到 `tom li` 和他的个人邮箱。** 邮件正文里也写着
"tom li"（`booking_sentence` 用账号名拼句）。

### 为什么我改不了

- `GET /v2/me` 有 `username` 字段，但 **v2 没有用户管理端点**
- `PATCH /v2/me {"username": "..."}` 返回 `status: success` 但 username
  纹丝不动——它静默忽略了未知字段
- API v1 已下线（"API v1 has been decommissioned"）

### 你要做的

登录 https://cal.com → Settings → Profile → Username，改成 `somwynsleep`
（先在 Cal.com 确认该用户名未被占用）。

改完告诉我，我这边：
1. 更新 `EMAIL_CALCOM_USERNAME`
2. 更新 `EMAIL_BOOKING_URL`（当前是 `https://cal.com/tom-li-xzuzvn/somwyn-intro`）
3. 重新验证预约页可预约
4. 如果 `booking_sentence` 仍会带出账号名，一并改掉

### 附带建议

账号邮箱是个人 Gmail。品牌化时一并换成 `sales@somwynsleep.com` 之类的
公司邮箱——预约确认邮件和改期通知都会走这个地址。

---

## 2. 三个真实客户的 step2 / step3 —— 你决定发不发

### 现状

| sequence | 收件人 | step1 | step2 (12-04) | step3 (12-08) |
|---|---|---|---|---|
| e03cc4f3 | info@discountspaequipment.com | 已发（带占位符） | 待发，已净化 | 待发，已净化 |
| 6a1a3ed9 | sales@thefitnessoutlet.com | 已发，干净 | 待发，干净 | 待发，干净 |
| c76b92dc | info@homecarewholesale.com | 已发，干净 | 待发，干净 | 待发，干净 |

campaign `883c2905` 状态 `active`。12-04 是**后天**。

### 关键机制（已验证）

`EMAIL_AUTO_SEND_ENABLED=false` 时，`api/app.py` 的 `_email_scheduler_loop`
整个循环直接 sleep，**一封都不会发**。这个开关在冷邮件路径上是**真实
生效**的（我一度以为它没接上，去读了 scheduler 函数体得出错误结论，
往上看到循环层守卫才纠正——记下来，免得下次又误判）。

### 怎么审

```bash
cd /home/caishide/qiflow-outbound/AI_Find_Customer/backend
TOKEN=$(grep -oP '(?<=^API_ACCESS_TOKEN=).*' .env)

# 看某个 sequence 的三封全文
curl -s "http://127.0.0.1:8000/api/v1/email-sequences/<sequence_id>" \
  -H "X-API-Key: $TOKEN" | python3 -m json.tool

# 看全部 campaign 概览
curl -s "http://127.0.0.1:8000/api/v1/hunts/ff02c3da-49d7-488a-bc1e-49a40dd7100e/email-campaigns" \
  -H "X-API-Key: $TOKEN" | python3 -m json.tool
```

### 放行的开关

```bash
# 改 .env
EMAIL_AUTO_SEND_ENABLED=true
sudo systemctl restart ai-hunter-api.service
```

**注意**：`EMAIL_REQUIRE_APPROVAL_BEFORE_SEND=true` 这个开关只作用于
**创建 sequence 那一刻**（从 hunt JSON 读 `manual_review` / `auto_send_eligible`），
**不影响已存在的 sequence 发送**。已建的三个 sequence 是当时手动放行的。

所以「审完再发」的实际做法是：**审 → 直接开 `EMAIL_AUTO_SEND_ENABLED`**。

### 我的建议

**只放 step2，step3 往后推。**

理由：

1. step1 是 12-01 发的，step2 是 12-04——间隔 3 天，正常节奏
2. step3 是 12-08，那时已有 7 天间隔，是"最后一次跟进"的定位
3. 如果 step2 发出后有回复，step3 应该是**基于对方的回复**写的，而不是
   预写的第三封。先看回复再决定 step3 说什么，质量高得多
4. 三家都发满三封，在对方毫无回应的情况下，是打扰

具体操作：

```bash
# 1. 只留 step2：把 step3 的排程往后挪，或直接取消
# 2. 开开关
# 3. 观察 Sent 与 reply_events
```

---

## 3. 阶梯报价 —— 现在不给，官网也不给

### 官网的立场（已核实 somwyn.com/wholesale/）

> Tell us the configuration, your target quantity, destination country and
> delivery window. **We reply within one business day with pricing**, the
> spec sheet and the wording guide.

> We quote the shipping options we can actually serve for your destination
> and port. Give us the country, the city and the volume, and we will come
> back with the options and landed cost. **We will not quote a route we have
> not shipped on.**

**官网没有价目表，而且是刻意的。** 现在自动回复的口径（MOQ 50、约两周
交期、一个工作日内按配置/数量/目的地/交期出价）**和官网完全一致**。

### 我的建议

**保持现状，不给固定价。**

理由：

1. 官网明确说"we will not quote a route we have not shipped on"——给
   固定价表等于承诺自己没验证过的交付能力
2. 这三个客户是美国分销商，目的地、港口、数量都不同，一刀切的价目表
   没有意义
3. 「一个工作日内出价」本身就是 B2B 采购的正常节奏，不构成障碍

### 什么时候才需要价目表

只有当客户**明确要**的时候。而且那时要给的是：
- 按数量的阶梯（50 / 100 / 300 / 500）
- 区分配置（standard unit / retail-ready kit / consumables）
- 明确运费口径（到门价 / FOB / 目的地）
- 有效期

这些数字**必须来自你**——成本、运费、目标毛利。我编不出来，也不该编。

---

## 4. 产品目录 PDF —— 官网没有，我已经做好了一份

### 现状（已核实）

我抓了 `somwyn.com/wholesale/` 和 `somwyn.com/product/ionic-foot-detox-spa/`，
**没有任何 PDF 链接**。

官网的原文是：

> Every order ships with a **spec sheet** and a **compliant wording guide**.
> That guide is a whitelist and blacklist: it lists the claims you may and
> may not make about the product.

**spec sheet 是随订单发货的实体文件，不是网上可下载物。**

所以客户问「send me the catalogue」时，现状是：自动回复只能说
"spec sheet ships with every order"——技术上正确，商业上 unhelpful。

### 已经做好的部分

**文件**：`backend/docs/assets/somwyn-wholesale-spec-sheet.pdf`（3 页，A4）

**生成器**：`backend/scripts/generate_spec_sheet.py`
重新生成：

```bash
env -u PYTHONPATH .venv/bin/python scripts/generate_spec_sheet.py
```

**关键设计**：所有事实都从 `emailing/product_facts.py` 读，脚本里不硬编码
任何一句话。所以 PDF 永远不会和邮件生成器允许说的话脱节。

**内容**（7 章）：

1. Configurations, MOQ and lead time —— 三种配置 + MOQ + 交期
2. OEM / ODM —— 五项能力
3. How an order works —— 四步流程
4. What buyers usually ask —— 六个买家常问（直接取自 BUYER_FAQ）
5. Pricing and freight —— 报价口径
6. Retail product reference —— 零售 SKU 参考
7. **Compliant wording guide** —— 允许说 / 不许说两张清单

**两处刻意留白**（不是遗漏，是不能编）：

- **Wholesale price tiers**：留了黄色 TODO 框，写明"按订单报价，阶梯表
  待运费与毛利基准确认后补上"
- **Certification**：留了黄色 TODO 框，明确写"本文件不主张任何 CE/FCC/
  UL/ETL/ISO/FDA 注册，若某型号签发证书，我们会书面提供证书号"

**验证过**：wkhtmltopdf 生成，字体嵌入正确（DejaVuSans + NotoSansCJKsc），
pdfminer 可提取全部文本，7 个章节完整无截断，中文正常。

### 需要你补的两处

1. **价格阶梯**（如果要放进去）——见第 3 条。数字必须来自你：成本、运费、
   目标毛利。
2. **认证信息**——如果你们实际持有某型号的证书（编号、适用型号、有效期），
   给我，我填进去并同步更新禁语表。没证书就保持现在的写法。

### 还需要做的：挂到官网

PDF 在 `docs/assets/`，客户拿不到。你需要：

- 传到 somwyn.com 的 `/wholesale/` 或 `/product/ionic-foot-detox-spa/`
- 在页面加一个下载链接
- 告诉客户时，邮件里就能给直接链接

目前自动回复说的是「spec sheet ships with every order」——挂上去之后
可以改成「you can download the spec sheet here: <URL>」，那时候告诉我
链接，我加进事实库。

---

## 4b. 合规措辞指南 —— 已包含在 PDF 第 7 章

它同时是**内部护栏**：邮件生成、报价、PDF 用同一份事实源，就不会出现
CE/FCC/FDA 这类未核实声明。这条链路已经闭合了。

如果你想让措辞指南也能单独下载（客户常问 "the wording guide"），我可以
把它拆成独立的第二份 PDF。

---

## 5. Mautic 培育链 —— 内容没做，不是管道坏了

### 现状（已核实）

| 表 | 行数 |
|---|---|
| `leads` | 45（全部有邮箱） |
| `lead_lists` | 1 条：`Somwyn_B2B_V1`（alias `somwynb2bv1`，已发布） |
| `lead_lists_leads` | **35 个 lead 在 list_id=1** |
| `campaigns` | **0** |
| `emails` | **0** |
| `campaign_leads` | 0 |
| `leads.points > 0` | 0 |

**管道是通的。** `QFcommonLeadPipe01`（active，24 节点）里的
「Mautic: 加入培育Segment (Somwyn_B2B_V1)」节点正常工作，35 个 ICP ≥ 70
的 lead 已经进了 segment。

**缺的是内容**：没有 campaign 挂在 `Somwyn_B2B_V1` 上，所以这 35 个 lead
静静地躺着，永远不会收到任何邮件。

### 这条链一旦建好就会真的发邮件

Mautic campaign 是定时自动发送的，**不受我们那套开关管**。建之前必须
确认内容合规，否则会重演「带着占位符/未核实声明的邮件真的发出去」。

### 我能做的

- 用 Mautic API（n8n 里有 `Mautic API` 凭据，type=`mauticApi`）建 campaign
- 写 3–5 封培育 email（标题 + 正文 + 发送节奏）
- 挂到 `Somwyn_B2B_V1`
- 每封都过一遍 `emailing/product_facts.py` 的禁语检查 + 占位符检查

### 需要你定的

1. **培育的目标是什么**？教育型（讲产品怎么卖、给选品建议）还是
   推进型（催样品、催报价）？两者节奏完全不同。
2. **发多少封、间隔多久**？我的建议：3 封，间隔 3 天 / 5 天 / 7 天。
3. **谁收口**？最后一句是「要不要报价」还是「要不要约通话」？
4. **要不要退订链接**？35 个美国 B2B 收件人，建议要有。

### 另一条工作流

`gtTCCiT0sTsXV7jB`「入站线索 → Mautic 培育（待启用）」——14 节点，含
Google Sheets 和 Slack 节点，那两个凭据大概率没配。**建议先不动它**，
专注把 campaign 内容做出来。

---

## 6. 一句话总结优先级

| 优先 | 事 | 谁做 | 为什么 |
|---|---|---|---|
| P0 | Cal.com 改 username 为 `somwynsleep` | **你**（网页端） | 客户现在看见的是个人账号名 |
| P0 | 审三个 step2，决定 12-04 发不发 | **你**（内容审）+ 我（开关） | 后天到期，不决定就自动跳过 |
| P1 | spec sheet PDF 挂到官网 | **你**（上传） | PDF 我已做好并验证 |
| P1 | 建 Mautic 培育 campaign | 我（技术）+ **你**（策略） | 35 个高分 lead 在躺着 |
| P2 | 给 Discount Spa Equipment 补解释邮件 | **你** | 我建议不补 |
| P2 | 阶梯报价填进 PDF | **你** | 官网刻意不给，现在口径一致 |
| P2 | 认证信息（若有）填进 PDF | **你** | 我查不到也没有 |

---

## 6b. 我在这一轮已经做完的事（不用你操心）

- 查清 Cal.com username 改不了的原因（v2 无用户管理端点，PATCH 静默忽略）
- 查清 `EMAIL_AUTO_SEND_ENABLED` 在冷邮件路径上**真实生效**（`app.py` 的
  `_email_scheduler_loop` 层守卫），12-04 的邮件不会自动发出
- 查清 `EMAIL_REQUIRE_APPROVAL_BEFORE_SEND` 只作用于**创建 sequence 那一刻**，
  不影响已存在的 sequence——这是审阅流程里最容易误解的一点
- 查清 Mautic 现状：segment `Somwyn_B2B_V1` 已存在且 35 个 lead 已加入，
  缺的是 campaign + email（内容没做，不是管道坏了）
- 查清官网没有可下载 PDF、spec sheet 是随单发货的实体文件
- 做好并验证 spec sheet PDF（3 页，7 章，含合规措辞指南）
- 修掉真实客户收到 `[Your Name]` 的事故（双层修复 + 队列净化）
- 写完这份操作手册

---

## 7. 附录：常用命令

```bash
cd /home/caishide/qiflow-outbound/AI_Find_Customer/backend
TOKEN=$(grep -oP '(?<=^API_ACCESS_TOKEN=).*' .env)

# 健康 + 开关
curl -s http://127.0.0.1:8000/api/v1/health
env -u PYTHONPATH .venv/bin/python -c "
import sys; sys.path.insert(0,'.')
from config.settings import get_settings
s=get_settings()
print('auto_reply :', s.email_reply_auto_response_enabled)
print('auto_send  :', s.email_auto_send_enabled)
print('require_apv:', s.email_require_approval_before_send)"

# 手动触发检测 / 同步
curl -sX POST http://127.0.0.1:8000/api/v1/email-replies/check -H "X-API-Key: $TOKEN"
curl -sX POST http://127.0.0.1:8000/api/v1/email-replies/booking/sync -H "X-API-Key: $TOKEN"

# 生产验收（14 项）
env -u PYTHONPATH .venv/bin/python scripts/production_acceptance.py

# 全仓测试
env -u PYTHONPATH .venv/bin/python -m pytest tests/ -q -p no:cacheprovider

# 查发件箱 / 收件箱实际内容
env -u PYTHONPATH .venv/bin/python -c "
import os, imaplib
for line in open('.env', encoding='utf-8'):
    line=line.strip()
    if not line or line.startswith('#') or '=' not in line: continue
    k,v=line.split('=',1); os.environ.setdefault(k,v)
M=imaplib.IMAP4_SSL(os.environ['EMAIL_IMAP_HOST'], int(os.environ['EMAIL_IMAP_PORT']))
M.login(os.environ['EMAIL_IMAP_USERNAME'], os.environ['EMAIL_IMAP_PASSWORD'])
for box in ('INBOX','Sent'):
    M.select(box, readonly=True)
    _,d=M.search(None,'ALL'); print(box, len(d[0].split()))
M.close(); M.logout()"

# Mautic 现状
PW=$(docker exec qiflow-mautic-db printenv MYSQL_PASSWORD)
docker exec -e MYSQL_PWD="$PW" qiflow-mautic-db mysql -umautic -N -B mautic -e "
select 'leads', count(*) from leads
union all select 'in_segment', count(*) from lead_lists_leads
union all select 'campaigns', count(*) from campaigns
union all select 'emails', count(*) from emails;"
```
