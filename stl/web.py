"""Web dashboard: paste a website or a phone number, watch the delays come in.

Run: .venv/bin/python -m stl serve  ->  http://127.0.0.1:8000
"""

from __future__ import annotations

import threading

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel

from . import config, db, persona, results
from .cli import add_input
from .phones import pretty

app = FastAPI(title="Speed-to-lead")
_running: set[int] = set()
_lock = threading.Lock()


class NewCompany(BaseModel):
    input: str
    name: str | None = None
    run: bool = True
    dry_run: bool = False


def _run_in_background(company_id: int, dry_run: bool) -> None:
    from .forms import run_form

    def job() -> None:
        try:
            run_form(db.get_company(company_id), dry_run=dry_run, headless=not dry_run)  # dry runs are shown
        finally:
            with _lock:
                _running.discard(company_id)

    with _lock:
        if company_id in _running:
            return
        _running.add(company_id)
    threading.Thread(target=job, daemon=True).start()


@app.get("/api/results")
def api_results() -> dict:
    from .cli import call_list

    rows = results.all_results()
    number = pretty(config.ALLO_US_NUMBER) if config.ALLO_US_NUMBER else "the Allo US line"
    to_call = {c["id"]: phone for c, phone, _ in call_list()}
    for r in rows:
        r["running"] = r["id"] in _running
        if r["id"] in to_call and r["contact_method"] != "call":
            first = r["prospect_name"].split()[0]
            r["todo"] = f"Call {pretty(to_call[r['id']])} from {number} as {r['prospect_name']}: " + \
                persona.CALL_SCRIPT.format(first=first, phone=number)
    return {"summary": results.summary(rows), "results": rows}


@app.post("/api/companies")
def api_add(body: NewCompany) -> dict:
    if not body.input.strip():
        raise HTTPException(400, "empty input")
    company = add_input(body.input, body.name)
    if company["input_type"] == "website" and body.run:
        _run_in_background(company["id"], body.dry_run)
    return company


@app.post("/api/companies/{company_id}/run")
def api_run(company_id: int, dry_run: bool = False) -> dict:
    company = db.get_company(company_id)
    if not company or company["input_type"] != "website":
        raise HTTPException(404, "no website company with this id")
    _run_in_background(company_id, dry_run)
    return {"started": company_id}


@app.get("/api/manual")
def api_manual() -> list[dict]:
    from .cli import manual_queue

    return manual_queue()


@app.post("/api/manual/{company_id}/submitted")
def api_manual_submitted(company_id: int) -> dict:
    from .cli import manual_queue, record_manual_submission

    item = next((x for x in manual_queue() if x["id"] == company_id), None)
    if not item:
        raise HTTPException(404, "not in the manual queue (already contacted?)")
    now = record_manual_submission(company_id, item["url"])
    return {"company_id": company_id, "contact_time": results.local(now)}


@app.post("/api/sync")
def api_sync() -> dict:
    from .sync import sync

    return sync(verbose=False)


@app.get("/export.csv", response_class=PlainTextResponse)
def export_csv() -> str:
    return results.to_csv(results.all_results())


@app.get("/export.json", response_class=PlainTextResponse)
def export_json() -> str:
    return results.to_json(results.all_results())


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return PAGE


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Speed-to-lead</title>
<style>
:root{--bg:#f7f7f5;--card:#fff;--ink:#1d1d1b;--muted:#6b6b66;--line:#e6e5e0;--accent:#0f6b4f;--ok:#0f6b4f;--warn:#a15c00;--bad:#b42318;--chip:#efeee9}
@media (prefers-color-scheme:dark){:root{--bg:#141413;--card:#1e1e1c;--ink:#ecebe6;--muted:#9c9b95;--line:#2f2f2c;--accent:#4fbf95;--ok:#4fbf95;--warn:#e0a24a;--bad:#f07a6f;--chip:#2a2a27}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,sans-serif}
main{max-width:1280px;margin:0 auto;padding:24px 16px 48px}
h1{font-size:22px;margin:0}.sub{color:var(--muted);margin:4px 0 20px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:18px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px}
.kpi b{display:block;font-size:22px;font-variant-numeric:tabular-nums}.kpi span{color:var(--muted);font-size:12px}
form{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}
input[type=text]{flex:1;min-width:240px;padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:var(--card);color:var(--ink);font:inherit}
button{padding:9px 14px;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--ink);font:inherit;cursor:pointer}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff}
label.dry{display:flex;align-items:center;gap:6px;color:var(--muted)}
.bar{display:flex;gap:8px;margin-bottom:12px;flex-wrap:wrap}
.wrap{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:12px}
table{border-collapse:collapse;width:100%;min-width:1100px}
th,td{text-align:left;padding:9px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:12px;color:var(--muted);font-weight:600;white-space:nowrap}
td.num{font-variant-numeric:tabular-nums;white-space:nowrap}
.chip{display:inline-block;padding:2px 8px;border-radius:999px;background:var(--chip);font-size:12px;white-space:nowrap}
.ok{color:var(--ok)}.warn{color:var(--warn)}.bad{color:var(--bad)}
.small{color:var(--muted);font-size:12px}.todo{color:var(--warn);font-size:12px;max-width:420px}
.delay{font-weight:600}
#manual h2{font-size:16px;margin:18px 0 8px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:12px;margin-bottom:18px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px}
.card .head{display:flex;justify-content:space-between;gap:8px;align-items:baseline;margin-bottom:8px}
.kv{display:grid;grid-template-columns:96px 1fr auto;gap:6px 8px;align-items:center;margin:10px 0}
.kv .v{font-size:13px;word-break:break-word}
.kv button{padding:3px 8px;font-size:12px}
.done{border-color:var(--ok)}
</style></head><body><main>
<h1>Speed-to-lead</h1>
<p class="sub">Paste a website or a phone number. The tool contacts the business as a prospect and measures how fast it calls or texts back.</p>
<div class="kpis" id="kpis"></div>
<form id="add"><input type="text" id="inp" placeholder="https://example-hvac.com  or  (305) 555-0123">
<label class="dry"><input type="checkbox" id="dry"> dry run (fill in a visible browser, don't submit)</label>
<button class="primary">Add &amp; contact</button></form>
<div class="bar"><button id="sync">Sync responses</button><a href="/export.csv"><button>Export CSV</button></a><a href="/export.json"><button>Export JSON</button></a><span class="small" id="msg"></span></div>
<div id="manual"></div>
<div class="wrap"><table><thead><tr>
<th>Company</th><th>Method</th><th>Status</th><th>Contact time</th><th>First callback</th><th>First text</th><th>First email</th>
<th>Delay</th><th>Channel</th><th>Human delay</th><th>Notes</th></tr></thead><tbody id="rows"></tbody></table></div>
<p class="small">Times are Miami time (ET). Delay = minutes between our contact and the first response on any channel; human delay ignores auto-replies.</p>
</main><script>
const $=s=>document.querySelector(s);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const cls=s=>({success:'ok',unconfirmed:'warn',no_answer:'warn',dry_run:'warn',failed:'bad',blocked_captcha:'bad',no_form:'bad',booking_only:'bad'}[s]||'');
const fmtDelay=m=>m===''||m==null?'—':(m<60?m+' min':(m/60).toFixed(1)+' h');
async function load(){
  const r=await fetch('/api/results');const d=await r.json();const s=d.summary;
  const k=[['Companies',s.companies],['Contacted',s.contacted],['Responded',s.responded+(s.contacted?` (${Math.round(100*s.responded/s.contacted)}%)`:'')],
    ['Median response',fmtDelay(s.median_response_min)],['Median human response',fmtDelay(s.median_human_response_min)],
    ['Human ≤ 5 min',s.within_5_min],['Claude / company','$'+s.llm_cost_per_company_usd]];
  $('#kpis').innerHTML=k.map(([a,b])=>`<div class="kpi"><b>${esc(b)}</b><span>${a}</span></div>`).join('');
  $('#rows').innerHTML=d.results.map(x=>`<tr>
    <td><b>${esc(x.company)}</b><div class="small">${esc(x.input)}</div><div class="small">as ${esc(x.prospect_name)}</div></td>
    <td>${esc(x.contact_method||'—')}</td>
    <td>${x.running?'<span class="chip warn">running…</span>':`<span class="chip ${cls(x.contact_status)}">${esc(x.contact_status||'—')}</span>`}
      ${x.input_type==='website'&&!x.running?`<div><button onclick="run(${x.id})" class="small">run</button></div>`:''}</td>
    <td class="num">${esc(x.contact_time||'—')}</td><td class="num">${esc(x.first_callback||'—')}</td>
    <td class="num">${esc(x.first_text_back||'—')}</td><td class="num">${esc(x.first_email_back||'—')}</td>
    <td class="num delay">${fmtDelay(x.response_delay_min)}</td><td>${esc(x.response_channel||'—')}</td>
    <td class="num">${fmtDelay(x.first_human_delay_min)}</td>
    <td>${x.todo?`<div class="todo">${esc(x.todo)}</div>`:''}<div class="small">${esc(x.notes)}</div>
      ${x.form_platform?`<div class="small">form: ${esc(x.form_platform)}</div>`:''}${x.site_tools?`<div class="small">tools: ${esc(x.site_tools)}</div>`:''}</td></tr>`).join('');
}
let MANUAL = [];
async function loadManual(){
  const r = await fetch('/api/manual'); MANUAL = await r.json();
  if(!MANUAL.length){ $('#manual').innerHTML=''; return; }
  const rows = [['Full name','full_name'],['First name','first_name'],['Last name','last_name'],['Email','email'],
    ['Phone','phone'],['Address','address'],['ZIP code','zip'],['Service','service'],['Message','message']];
  $('#manual').innerHTML = `<h2>To submit by hand (${MANUAL.length}) — CAPTCHA</h2>
  <p class="small">1. Open the form in your browser · 2. Copy the values · 3. Solve the CAPTCHA and submit · 4. Click “I submitted it” right away (the time is recorded). Phone: if a flag picker appears, choose 🇺🇸 United States (+1). Address: only if required.</p>
  <div class="cards">` + MANUAL.map((m,i)=>`<div class="card" id="m${m.id}">
    <div class="head"><b>#${m.id} ${esc(m.company)}</b><span class="small">${esc((m.why||'').slice(0,60))}</span></div>
    <a href="${esc(m.url)}" target="_blank" rel="noopener"><button class="primary">1. Open the form ↗</button></a>
    ${m.popup?`<div class="small">then click “${esc(m.popup)}” on the page</div>`:''}
    <div class="kv">${rows.map(([l,k])=>`<span class="small">${l}</span><span class="v">${esc(m[k])}</span><button onclick="cp(${i},'${k}',this)">Copy</button>`).join('')}</div>
    <button class="primary" onclick="sent(${m.id},this)">I submitted it ✅</button></div>`).join('') + `</div>`;
}
async function cp(i,k,btn){ try{ await navigator.clipboard.writeText(MANUAL[i][k]); btn.textContent='Copied ✓'; setTimeout(()=>btn.textContent='Copy',1500);}catch(e){ btn.textContent='⚠️'; } }
async function sent(id,btn){
  if(!confirm('Was the form submitted (CAPTCHA solved)?')) return;
  btn.disabled=true; const r = await fetch(`/api/manual/${id}/submitted`,{method:'POST'}); const d = await r.json();
  $('#m'+id).classList.add('done'); btn.textContent = d.contact_time ? `Recorded at ${d.contact_time} (Miami)` : 'Error';
  setTimeout(()=>{loadManual(); load();}, 1200);
}
async function run(id){await fetch(`/api/companies/${id}/run?dry_run=${$('#dry').checked}`,{method:'POST'});load();}
$('#add').onsubmit=async e=>{e.preventDefault();const v=$('#inp').value.trim();if(!v)return;
  await fetch('/api/companies',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({input:v,dry_run:$('#dry').checked})});
  $('#inp').value='';load();};
$('#sync').onclick=async()=>{$('#msg').textContent='syncing…';const r=await fetch('/api/sync',{method:'POST'});const s=await r.json();
  $('#msg').textContent=`synced: ${s.allo_new??0} new calls/texts, ${s.gmail_new??0} new emails, ${s.attributed??0} attributed`;load();};
load();loadManual();setInterval(load,15000);
</script></body></html>
"""
