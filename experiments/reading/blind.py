"""从单次答题记录生成离线盲评页和独立对照表。"""

import argparse
import json
import re
from pathlib import Path
from secrets import SystemRandom, token_hex

RUN = re.compile(r"(codex|pi)-(q[0-3]|long[01])-([A-E]|overview)")
QUESTIONS = ("q0", "q1", "q2", "q3", "long0", "long1")
random = SystemRandom()


def load_runs(root):
    runs = {name: {} for name in QUESTIONS}
    for folder in root.iterdir():
        match = RUN.fullmatch(folder.name)
        if not match or not folder.is_dir():
            continue
        meta = folder / "meta.json"
        if not meta.exists() or json.loads(meta.read_text())["status"] != "done":
            continue
        model, name, group = match.groups()
        prompt = (folder / "prompt.txt").read_text()
        question = re.search(r"^读者问题：[ \t]*(.+)$", prompt, re.MULTILINE)
        if not question or not question[1].strip():
            raise SystemExit(f"{folder} 缺少读者问题")
        runs[name][model, group] = (
            question[1].strip(),
            (folder / "answer.txt").read_text(),
        )
    return runs


def build(root):
    batch = token_hex(12)
    pages = []
    key = {}
    for name, runs in load_runs(root).items():
        if len(runs) < 2:
            continue
        questions = {question for question, _ in runs.values()}
        if len(questions) != 1:
            raise SystemExit(f"{name} 各份记录的读者问题不一致")
        entries = list(runs)
        random.shuffle(entries)
        ids = {entry: f"{i:02}" for i, entry in enumerate(entries, 1)}
        number = len(pages) + 1
        pages.append(
            {
                "number": number,
                "question": questions.pop(),
                "answers": {ids[e]: runs[e][1] for e in entries},
            }
        )
        key[number] = {ids[e]: f"{e[0]}-{name}-{e[1]}" for e in entries}
    if not pages:
        raise SystemExit("没有可配对的已完成记录")
    return {"batch": batch, "pages": pages}, {"batch": batch, "runs": key}


HTML = r"""<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>阅读盲评</title>
<style>
*{box-sizing:border-box}
body{margin:0 auto;padding:24px clamp(14px,4vw,64px);max-width:1500px;background:#f6f5ef;color:#202f2d;font:16px/1.65 system-ui,sans-serif}
header,nav,footer,.choices{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
header{border-bottom:1px solid #cdd6cf;padding-bottom:16px}
strong{font-size:21px;margin-right:auto}
button,select,textarea{font:inherit;color:inherit;background:white;border:1px solid #bdcac3;border-radius:8px;padding:8px 14px}
button,select{cursor:pointer}
button:disabled{opacity:.4;cursor:default}
button:enabled:hover,select:hover{border-color:#146053}
button[aria-pressed=true],.primary,#download{background:#16594e;color:white;border-color:#16594e}
nav{margin-top:22px}
[hidden]{display:none!important}
#tabs{display:flex;gap:6px;flex-wrap:wrap;margin:12px 0}
details{margin:16px 0;border-top:1px solid #dce0d8;padding-top:12px}
summary{cursor:pointer;color:#16594e}
#write{min-width:0}
#mine{font:18px/1.8 serif;min-height:52vh}
#saved{display:block;margin-top:8px}
#hint{margin-bottom:14px;color:#51645d}
#position{margin-right:auto}
h1{font:600 clamp(20px,2vw,28px)/1.55 serif;margin:20px 0;overflow-wrap:anywhere}
main{display:grid;grid-template-columns:1fr 1fr;gap:18px}
article{min-width:0;background:#fffefa;border:1px solid #dce0d8;border-radius:12px;padding:clamp(16px,2vw,32px)}
h2{font-size:16px;color:#16594e;margin:0 0 14px}
p{font:18px/1.9 serif;white-space:pre-wrap;overflow-wrap:anywhere;margin:0}
footer{margin:20px 0 10px}
.choices{margin-right:auto}
#saved,#progress{color:#51645d;font-size:14px}
textarea{display:block;margin-top:6px;width:100%;resize:vertical}
@media(max-width:720px){main{grid-template-columns:1fr}p{font-size:17px}header{gap:6px}button,select{padding:8px 10px}#progress{order:3;width:100%}}
</style>
<header><strong>阅读盲评</strong><span id="progress"></span><button id="download">导出 JSON</button></header>
<nav><select id="topic" aria-label="切换题目"></select><span id="position"></span>
<button id="prev">撤回上一轮</button></nav>
<h1 id="question"></h1>
<div id="hint"></div>
<div id="tabs" aria-label="保留的回答"></div>
<div class="choices" id="combine"></div>
<main>
<article><h2 id="left"></h2><p id="first"></p>
<footer id="merge" hidden>
<button id="reset">用这份做底稿</button>
<button id="append">追加全文</button>
<button id="excerpt">追加选中文字</button>
</footer>
<div id="members"></div>
</article>
<article id="new"><h2 id="right"></h2><p id="second"></p></article>
<section id="write" hidden>
<label>我的答案<textarea id="mine"></textarea></label>
<footer><button id="confirm" class="primary">确认本题答案</button></footer>
</section>
</main>
<section id="compare">
<label>理由（选填）<textarea id="reason" rows="2" placeholder="哪一处让你作出这个判断？"></textarea></label>
<footer class="choices">
<button value="left">留左边</button><button value="right">留右边</button>
<button value="tie">平局，都留下</button>
<button value="same">核心相同，归为一组</button>
</footer>
</section>
<span id="saved" role="status"></span>
<script type="application/json" id="data">__DATA__</script>
<script>
const el = id => document.getElementById(id);
const {batch,pages} = JSON.parse(el('data').textContent);
const storageKey = 'reading-winner-' + batch;
const buttons = document.querySelectorAll('#compare button');
const orders = pages.map(p=>Object.keys(p.answers).sort());
const total = orders.reduce((n,ids)=>n+ids.length-1,0);
let state = {topic:0, rounds:pages.map(()=>({reviews:[],reason:'',draft:null,confirmed:false}))};
try { state = JSON.parse(localStorage.getItem(storageKey)) || state; } catch {}
for (const page of pages) el('topic').add(new Option('',page.number-1));
const current = ()=>state.rounds[state.topic];
function retain(ids,review){
  const {left,right,choice}=review;
  if (choice==='tie' || choice==='same') return [...ids,right];
  return choice==='right'?ids.map(id=>id===left?right:id):ids;
}
for (const [i,r] of state.rounds.entries()){
  // 旧版平局只记左边胜出。按原比较对象回放，找回当时的另一份。
  let ids=[orders[i][0]];
  for (const review of r.reviews){
    review.before ??= ids;
    ids=retain(review.before,review);
    if (review.choice==='tie') review.winner=null;
  }
  r.kept ??= ids;
  r.grouped ??= {};
  r.active ??= r.kept[0];
  r.additions ??= [];
}
function challenger(i){
  return orders[i][state.rounds[i].reviews.length+1];
}
function save(){
  try {
    localStorage.setItem(storageKey,JSON.stringify(state));
    el('saved').textContent = '已保存到本机';
  } catch {
    el('saved').textContent = '浏览器无法保存，请及时导出';
  }
}
function progress(){
  for (const [j,round] of state.rounds.entries()){
    el('topic').options[j].text = '第 '+(j+1)+' 题'+(round.confirmed?' ✓':!challenger(j)?' · 待确认':'');
  }
  const done = state.rounds.reduce((n,t)=>n+t.reviews.length,0);
  const count = state.rounds.filter(t=>t.confirmed).length;
  el('progress').textContent = '已比较 '+done+' / '+total+' 轮 · 已确认 '+count+' / '+pages.length+' 题';
  el('confirm').textContent = current().confirmed?'已确认':count+1===pages.length?'确认最后一题':'确认并转到未完成题';
}
function groups(r){
  return r.kept.filter(id=>!r.grouped[id]).map(representative=>({
    representative, members:[representative,...r.kept.filter(id=>r.grouped[id]===representative)]
  }));
}
function detach(r,id){
  const rest=r.kept.filter(k=>r.grouped[k]===id);
  delete r.grouped[id];
  if (rest.length){
    delete r.grouped[rest[0]];
    for (const k of rest.slice(1)) r.grouped[k]=rest[0];
  }
}
function action(parent,label,onclick){
  const button=document.createElement('button');
  button.textContent=label;
  button.onclick=onclick;
  parent.append(button);
  return button;
}
function render(){
  const i = state.topic, page = pages[i], r = current();
  const left = r.active, right = challenger(i);
  el('topic').value = i;
  progress();
  el('question').textContent = page.question;
  el('prev').disabled = !r.reviews.length;
  el('compare').hidden = el('new').hidden = !right;
  el('write').hidden = el('merge').hidden = !!right;
  el('tabs').replaceChildren();
  el('members').replaceChildren();
  el('combine').replaceChildren();
  const all=groups(r);
  const source=all.find(group=>group.representative===left).members;
  const from=source.length>1?left+' 整组（'+source.length+' 份）':left;
  for (const {representative:id,members} of all){
    const label='回答 '+id+(members.length>1?' · '+members.length+' 份':'');
    const tab=action(el('tabs'),label,()=>{r.active=id; render();});
    tab.setAttribute('aria-pressed',id===left);
    if (id!==left){
      action(el('combine'),'将 '+from+' 并入 '+id+' 组',()=>{
        for (const member of source) r.grouped[member]=id;
        r.active=id;
        render();
      });
      continue;
    }
    el('left').textContent = (members.length>1?'组代表':'已留')+' · 回答 '+left;
    for (const member of members.slice(1)){
      const detail=document.createElement('details');
      const title=document.createElement('summary'), text=document.createElement('p');
      title.textContent='同组回答 '+member+' · 展开原文';
      text.textContent=page.answers[member];
      const bar=document.createElement('footer');
      action(bar,'设为代表',()=>{
        for (const k of members) r.grouped[k]=member;
        delete r.grouped[member];
        r.active=member;
        render();
      });
      action(bar,'拆出单列',()=>{detach(r,member); render();});
      if (!right){
        action(bar,'用这份做底稿',()=>reset(member));
        action(bar,'追加全文',()=>append(member,text.textContent));
        action(bar,'追加选中文字',()=>excerpt(member,text)).onmousedown=e=>e.preventDefault();
      }
      detail.append(title,text,bar);
      el('members').append(detail);
    }
  }
  if (r.kept.length>1){
    action(el('tabs'),'移除 '+left,()=>{
      detach(r,left);
      r.kept=r.kept.filter(id=>id!==left);
      r.active=groups(r)[0].representative;
      r.confirmed=false;
      render();
    });
  }
  el('first').textContent = page.answers[left];
  if (right){
    el('position').textContent = '第 '+(r.reviews.length+1)+' / '+(orders[i].length-1)+' 轮';
    el('hint').textContent = '平局时分开保留。归组时左边先当代表，可展开同组原文换代表。留右边只淘汰当前左边这一份。';
    el('right').textContent = '新加入 · 回答 '+right;
    el('second').textContent = page.answers[right];
    el('reason').value = r.reason;
  } else {
    el('position').textContent = '已留 '+r.kept.length+' 份';
    el('mine').value = r.draft ?? page.answers[r.kept[0]];
    el('hint').textContent = r.confirmed?'已确认，仍可修改。修改后请重新确认。':
      '底稿来自回答 '+(r.base ?? r.kept[0])+'。切换编号查看原文，选中喜欢的段落后可追加到草稿末尾。';
    el('confirm').disabled = r.confirmed || !el('mine').value.trim();
  }
  save();
  window.scrollTo(0,0);
}
el('topic').onchange = e=>{state.topic=Number(e.target.value); render();};
el('prev').onclick = ()=>{
  const r=current();
  const last=r.reviews.pop();
  r.reason=last.reason;
  r.kept=last.before;
  r.grouped=last.groupsBefore ?? {};
  r.active=last.left;
  r.confirmed=false;
  render();
};
for (const b of buttons) b.onclick = ()=>{
  const i=state.topic, r=current(), left=r.active, right=challenger(i);
  const choice=b.value;
  const review={number:i+1,pair:r.reviews.length+1,left,right,choice,before:r.kept,groupsBefore:{...r.grouped},
    winner:choice==='left'?left:choice==='right'?right:null,reason:r.reason};
  r.reviews.push(review);
  if (choice==='same') r.grouped[right]=left;
  if (choice==='right') detach(r,left);
  r.kept=retain(r.kept,review);
  r.active=review.winner ?? left;
  if (!challenger(i) && r.draft===null){
    r.base=r.active;
    r.draft=pages[i].answers[r.base];
  }
  r.reason='';
  render();
};
el('reason').oninput = e=>{current().reason=e.target.value; save();};
function captureDraft(){
  const r=current();
  r.base ??= r.kept[0];
  r.draft=el('mine').value;
  return r;
}
el('mine').oninput = ()=>{
  const r=captureDraft();
  r.confirmed=false;
  el('confirm').disabled=!r.draft.trim();
  progress();
  el('hint').textContent='正在编辑基于回答 '+r.base+' 的草稿。';
  save();
};
function reset(id){
  const r=current();
  if (!confirm('用回答 '+id+' 替换当前草稿？')) return;
  Object.assign(r,{draft:pages[state.topic].answers[id],base:id,additions:[],confirmed:false});
  render();
}
function append(id,text){
  const r=current(), mine=el('mine');
  r.additions.push({id,text});
  mine.value+=(mine.value?'\n\n':'')+text;
  mine.oninput();
  mine.focus();
  mine.scrollTop=mine.scrollHeight;
}
function excerpt(id,source){
  const s=window.getSelection();
  if (!s.toString().trim() || !source.contains(s.anchorNode) || !source.contains(s.focusNode)){
    alert('请先在当前回答中选中要追加的文字。');
    return;
  }
  append(id,s.toString());
}
el('reset').onclick=()=>reset(current().active);
el('append').onclick=()=>append(current().active,el('first').textContent);
el('excerpt').onmousedown=e=>e.preventDefault();
el('excerpt').onclick=()=>excerpt(current().active,el('first'));
el('confirm').onclick = ()=>{
  const r=captureDraft();
  r.confirmed=true;
  const next=state.rounds.findIndex(t=>!t.confirmed);
  if (next>=0) state.topic=next;
  render();
};
el('download').onclick = ()=>{
  const reviews=state.rounds.flatMap(t=>t.reviews);
  const answers=state.rounds.map((r,i)=>({
    number:i+1,question:pages[i].question,winner:!challenger(i) && r.kept.length===1?r.kept[0]:null,
    groups:groups(r),retained:r.kept.map(id=>({id,text:pages[i].answers[id]})),
    additions:r.additions,base:r.base ?? null,
    original:r.base?pages[i].answers[r.base]:null,
    humanAnswer:r.confirmed?r.draft:null,draft:r.confirmed?null:r.draft
  }));
  const blob = new Blob([JSON.stringify({batch,reviews,answers},null,2)],{type:'application/json'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = '阅读盲评-'+batch+'.json';
  a.click();
  setTimeout(()=>URL.revokeObjectURL(a.href),1000);
};
render();
</script>
</html>
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("outdir", type=Path)
    args = parser.parse_args()
    data, key = build(args.records)
    args.outdir.mkdir(parents=True)
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    (args.outdir / "index.html").write_text(HTML.replace("__DATA__", payload))
    (args.outdir / "key.json").write_text(json.dumps(key, indent=2) + "\n")


if __name__ == "__main__":
    main()
