"""从单次答题记录生成离线盲评页和独立对照表。"""

import argparse
import json
import re
from itertools import combinations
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
        pairs = []
        for a, b in combinations(entries, 2):
            if a[0] == b[0] or a[1] == b[1]:
                pairs.append(random.sample([ids[a], ids[b]], 2))
        if not pairs:
            continue
        random.shuffle(pairs)
        number = len(pages) + 1
        pages.append(
            {
                "number": number,
                "question": questions.pop(),
                "answers": {ids[e]: runs[e][1] for e in entries},
                "pairs": pairs,
            }
        )
        key[number] = {ids[e]: f"{e[0]}-{name}-{e[1]}" for e in entries}
    if not pages:
        raise SystemExit("没有可配对的已完成记录")
    return {"batch": batch, "pages": pages}, {"batch": batch, "runs": key}


HTML = """<!doctype html>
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
button[aria-pressed=true],#download{background:#16594e;color:white;border-color:#16594e}
nav{margin-top:22px}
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
<button id="prev">上一对</button><button id="next">下一对</button></nav>
<h1 id="question"></h1>
<main>
<article><h2 id="left"></h2><p id="first"></p></article>
<article><h2 id="right"></h2><p id="second"></p></article>
</main>
<footer><div class="choices">
<button value="left">选左</button><button value="right">选右</button>
<button value="tie">平局</button><button value="skip">跳过</button>
</div><span id="saved" role="status"></span></footer>
<label>理由（选填）<textarea id="reason" rows="3" placeholder="哪一处让你作出这个判断？"></textarea></label>
<script type="application/json" id="data">__DATA__</script>
<script>
const el = id => document.getElementById(id);
const {batch,pages} = JSON.parse(el('data').textContent);
const storageKey = 'reading-' + batch;
const buttons = document.querySelectorAll('.choices button');
let state = {topic:0, positions:pages.map(()=>0), reviews:{}};
try { state = JSON.parse(localStorage.getItem(storageKey)) || state; } catch {}
for (const page of pages) el('topic').add(new Option('第 '+page.number+' 题',page.number-1));

function save(){
  try {
    localStorage.setItem(storageKey,JSON.stringify(state));
    el('saved').textContent = '已保存到本机';
  } catch {
    el('saved').textContent = '浏览器无法保存，请及时导出';
  }
}
function current(){
  const page = pages[state.topic], index = state.positions[state.topic];
  const [left,right] = page.pairs[index];
  const id = page.number+'-'+index;
  const review = state.reviews[id] ??= {number:page.number,pair:index+1,left,right,choice:null,reason:''};
  return {page,index,review};
}
function render(){
  const {page,index,review} = current();
  el('topic').value = state.topic;
  el('position').textContent = '第 '+(index+1)+' / '+page.pairs.length+' 对';
  el('prev').disabled = index===0;
  el('next').disabled = index===page.pairs.length-1;
  el('question').textContent = page.question;
  el('left').textContent = '左 · 回答 '+review.left;
  el('right').textContent = '右 · 回答 '+review.right;
  el('first').textContent = page.answers[review.left];
  el('second').textContent = page.answers[review.right];
  el('reason').value = review.reason;
  for (const b of buttons) b.setAttribute('aria-pressed',b.value===review.choice);
  const done = Object.values(state.reviews).filter(r=>r.choice).length;
  el('progress').textContent = '已处理 '+done+' / '+pages.reduce((n,p)=>n+p.pairs.length,0)+' 对';
  save();
}
function move(step){
  state.positions[state.topic] += step;
  render();
  window.scrollTo(0,0);
}
el('topic').onchange = e => {state.topic = Number(e.target.value); move(0);};
el('prev').onclick = ()=>move(-1);
el('next').onclick = ()=>move(1);
for (const b of buttons) b.onclick = ()=>{current().review.choice=b.value; render();};
el('reason').oninput = e => {current().review.reason=e.target.value; save();};
el('download').onclick = ()=>{
  const reviews = Object.values(state.reviews).filter(r=>r.choice || r.reason);
  const blob = new Blob([JSON.stringify({batch,reviews},null,2)],{type:'application/json'});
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
