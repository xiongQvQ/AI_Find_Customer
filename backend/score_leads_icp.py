"""按 n8n 10-main-pipeline "LLM: ICP 打分"节点标准给 hunt 线索打分（v2）。

用法: .venv/bin/python score_leads_icp.py <hunt_id>
v2 改动:
  1. ICP prompt 重写——分销商/批发商提为最高权重（用户最优客户），竞品制造商判低分
  2. 线索按公司去重后再打分（同公司只保留第一条，省 LLM 调用）
  3. 打分结果持久化写回 hunt JSON（lead["icp_score"] / lead["icp_why"]），避免重复烧分
"""
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent / ".env")

HUNTS_DIR = Path(__file__).resolve().parent / "data" / "hunts"

SYSTEM_PROMPT = (
    "你是B2B外贸ICP评审。产品: CE/FCC认证离子足浴排毒机(ionic foot bath detox machine)工厂直供,"
    "配套电极阵列(arrays)耗材复购,OEM/ODM低起订量。\n"
    "评分锚点(严格按此区间打分):\n"
    "- 85-100: 分销商/批发商/进口商/经销商(wholesale, distributor, importer, reseller, B2B supply)"
    " —— 最优客户,一次采购量大且有复购\n"
    "- 70-84: 电商转售卖家(Amazon/eBay/Shopify/独立站卖家, wellness/health设备类目)\n"
    "- 55-69: spa/美容/健康设备采购方(spa supplies店, salon equipment dealer, 诊所集团采购)\n"
    "- 30-54: 相关但弱关联(普通美容院服务商、健康博客、综合杂货零售)\n"
    "- 0-29: 不匹配(最终消费者、纯内容站)或竞品(同品类品牌制造商/工厂,如IonCleanse/EB Pro本体品牌商)\n"
    "注意: 竞品制造商不是客户,即使产品高度相关也必须<=29。分销商即使网站简陋,只要证据表明"
    "它在做设备分销,就应给85+。\n"
    "已知竞品黑名单(这些品牌/公司的制造商母公司出现时必须<=29,是竞争对手不是客户):\n"
    "- A Major Difference / AMD (IonCleanse品牌母公司)\n"
    "- EB Pro / HEALTHandMED\n"
    "- Veicomtech / VnioLife / Lecaung / Idudbid / BetterHealth\n"
    "注意: 母公司名往往不带品牌名(如 IonCleanse 的母公司叫 A Major Difference),"
    "发现理由或 profile 里提到这些品牌是'自己生产/销售'时按竞品处理;"
    "但只是'转售/经销'这些品牌的,是经销商,给高分。\n"
    '只输出JSON: {"score": 0-100整数, "why": 一句话中文理由}。'
)

def build_user_prompt(lead: dict) -> str:
    contact = (lead.get("contact_name") or lead.get("name") or "")
    title = lead.get("title") or lead.get("contact_title") or ""
    company = lead.get("company_name") or lead.get("company") or ""
    reason = lead.get("reason") or lead.get("source_reason") or ""
    profile_text = lead.get("profile_text") or lead.get("snippet") or json.dumps(
        {k: lead.get(k) for k in ("email", "phone", "website", "linkedin", "address") if lead.get(k)},
        ensure_ascii=False)
    return f"线索职称: {title}\n联系人: {contact}\n公司: {company}\nAI发现理由: {reason}\nProfile原文: {str(profile_text)[:600]}"


def dedup_leads(leads: list) -> list:
    """按公司名去重（同公司保留信息最全的一条）。"""
    def norm(name: str) -> str:
        return "".join(c for c in (name or "").lower() if c.isalnum())

    best: dict = {}
    order: list = []
    for l in leads:
        name = l.get("company_name") or l.get("company") or ""
        key = norm(name) or (l.get("website") or l.get("link") or str(id(l)))
        if key not in best:
            best[key] = l
            order.append(key)
        else:
            prev = best[key]
            # 保留 emails / profile 信息更多的那条
            if len(l.get("emails") or []) > len(prev.get("emails") or []):
                best[key] = {**prev, **{k: v for k, v in l.items() if v}}
    return [best[k] for k in order]


async def score_one(model, key, base, lead):
    import litellm
    try:
        r = await litellm.acompletion(
            model=model,
            messages=[{"role": "system", "content": SYSTEM_PROMPT},
                      {"role": "user", "content": build_user_prompt(lead)}],
            temperature=0, max_tokens=2000,
            api_key=key, base_url=base,
        )
        raw = (r.choices[0].message.content or "").strip()
        try:
            v = json.loads(raw)
        except Exception:
            import re
            m = re.search(r"\{.*\}", raw, re.S)
            v = json.loads(m.group()) if m else {"score": 0, "why": raw[:80]}
        return int(v.get("score") or 0), v.get("why", "")
    except Exception as e:
        return -1, f"scoring error: {str(e)[:80]}"


async def main():
    hunt_id = sys.argv[1]
    path = HUNTS_DIR / f"{hunt_id}.json"
    data = json.loads(path.read_text())
    container = data.get("result") or data
    leads = container.get("leads") or []
    if not leads:
        print("NO_LEADS"); return

    unique = dedup_leads(leads)
    print(f"线索 {len(leads)} 条 -> 去重后 {len(unique)} 家公司\n")

    model = os.environ["LLM_MODEL"]; key = os.environ["MINIMAX_API_KEY"]; base = os.environ.get("MINIMAX_API_BASE", "")
    sem = asyncio.Semaphore(3)
    async def run(l):
        async with sem:
            s, w = await score_one(model, key, base, l)
            return l, s, w
    out = await asyncio.gather(*(run(l) for l in unique))
    out.sort(key=lambda x: -x[1])

    # 持久化写回 hunt JSON
    score_by_key = {}
    for l, s, w in out:
        name = l.get("company_name") or l.get("company") or ""
        score_by_key[(name.lower(), l.get("website") or "")] = (s, w)
    for l in container.get("leads", []):
        name = (l.get("company_name") or l.get("company") or "").lower()
        hit = score_by_key.get((name, l.get("website") or ""))
        if hit:
            l["icp_score"], l["icp_why"] = hit
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    print("已持久化 icp_score/icp_why 到 hunt JSON\n")

    print(f"{'分':>4}  {'公司':<38} {'邮箱数':<6} {'网站':<30} 理由")
    print("-" * 120)
    for l, s, w in out:
        company = (l.get("company_name") or l.get("company") or "?")[:36]
        n_email = len(l.get("emails") or [])
        site = (l.get("website") or "?")[:28]
        print(f"{s:>4}  {company:<38} {n_email:<6} {site:<30} {w}")
    hot = sum(1 for _, s, _ in out if s >= 80); mid = sum(1 for _, s, _ in out if 40 <= s < 80); low = sum(1 for _, s, _ in out if 0 <= s < 40)
    print(f"\n合计 {len(out)} 家: 高匹配(>=80) {hot} | 中等(40-79) {mid} | 不匹配(<40) {low}")

asyncio.run(main())
