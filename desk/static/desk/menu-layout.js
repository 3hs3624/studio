// Menu layout editor (ADR-062): groups, their icons (ADR-114), order, names and which entries are shown, per area.
// A hidden group or entry (ADR-119) keeps its place here, greyed, and is not drawn in the menu.
// State is written into the [data-json=groups] textarea that config-forms.js posts; editing the textarea
// (advanced mode) reloads the editor. The server validates everything again on save.
(()=>{'use strict';
const holder=document.querySelector('[data-menu-editor]'),source=document.getElementById('menu-layout-data');
if(!holder||!source)return;
const data=JSON.parse(source.textContent),area=holder.closest('form').querySelector('[data-json=groups]');
const icons=Object.fromEntries(data.icons.map(i=>[i.key,i])),itemIcons=Object.fromEntries(data.items.map(i=>[i.key,i.icon]));
const labels=Object.fromEntries(data.items.map(i=>[i.key,i.label]));
let groups=structuredClone(data.groups);
const el=(tag,attrs={},...children)=>{
  const node=document.createElement(tag);
  for(const[k,v]of Object.entries(attrs)){if(k==='text')node.textContent=v;else if(k==='class')node.className=v;else if(k==='value')node.value=v;else if(k.startsWith('on'))node.addEventListener(k.slice(2),v);else node.setAttribute(k,v);}
  node.append(...children.filter(Boolean));return node;
};
// The icon seen when the menu is folded: the chosen one, else that of the first entry (menu_icons.group_icon)
const own=group=>{for(const item of group.items){if('path' in item)return 'apps';if(itemIcons[item.key])return itemIcons[item.key];}return 'folder';};
const draw=key=>{const make=(tag,attrs)=>{const n=document.createElementNS('http://www.w3.org/2000/svg',tag);for(const[k,v]of Object.entries(attrs))n.setAttribute(k,v);return n;};
  const svg=make('svg',{class:'nav-icon',width:20,height:20,viewBox:'0 0 24 24','aria-hidden':'true'});svg.append(make('path',{d:icons[key].path}));return svg;};
const picker=document.getElementById('menu-icon-picker');
function pick(group,n){
  const choose=key=>{if(key)group.icon=key;else delete group.icon;picker.close();render();holder.querySelectorAll('.menu-icon-button')[n]?.focus();};
  const choice=(key,shown,text)=>{const b=el('button',{type:'button',class:'menu-icon-choice','aria-pressed':String((group.icon||'')===key),onclick:()=>choose(key)});b.append(draw(shown),el('span',{text}));return b;};
  picker.querySelector('.dialog-title').textContent=(group.title||'그룹')+' 아이콘 고르기';
  picker.querySelector('[data-menu-icons]').replaceChildren(choice('',own(group),'자동 (첫 메뉴 기준)'),...data.icons.map(i=>choice(i.key,i.key,i.label)));
  desk.show(picker);
}
function iconButton(group,n){
  const key=icons[group.icon]?group.icon:own(group),label=(group.title||'그룹')+' 그룹 아이콘 고르기, 지금: '+icons[key].label;
  const b=el('button',{type:'button',class:'secondary app-editor-mini menu-icon-button','aria-label':label,title:'아이콘: '+icons[key].label,'aria-haspopup':'dialog',onclick:()=>pick(group,n)});b.append(draw(key));return b;
}
const write=()=>{area.value=JSON.stringify(groups,null,2);};
const move=(list,from,to)=>{if(to<0||to>=list.length)return;const[x]=list.splice(from,1);list.splice(to,0,x);render();};
const button=(text,label,handler)=>el('button',{type:'button',class:'secondary app-editor-mini','aria-label':label,title:label,text,onclick:handler});
// [숨기기] / [보이기] of a group or an entry; `n` finds the same button again after the editor is drawn anew
let switches=0;
function hide(x,name){const n=switches++;return el('button',{type:'button',class:'secondary app-editor-mini menu-hide','aria-label':name+(x.hidden?' 보이기':' 숨기기'),title:x.hidden?'왼쪽 메뉴에 다시 보이기':'왼쪽 메뉴에서 숨기기. 자리와 이름은 남습니다',text:x.hidden?'보이기':'숨기기',
  onclick:()=>{if(x.hidden)delete x.hidden;else x.hidden=true;render();holder.querySelectorAll('.menu-hide')[n]?.focus();}});}
const tag=x=>x.hidden?el('span',{class:'badge',text:'숨김'}):null;
const controls=(list,i,name)=>[button('↑',name+' 위로',()=>move(list,i,i-1)),button('↓',name+' 아래로',()=>move(list,i,i+1)),button('✕',name+' 빼기',()=>{list.splice(i,1);render();})];
function row(group,item,i){
  const name=item.label||labels[item.key]||item.path||item.key;
  const label=el('input',{value:name,maxlength:'40','aria-label':name+' 메뉴 이름',oninput:e=>{const v=e.target.value.trim();if(item.key&&(!v||v===labels[item.key]))delete item.label;else item.label=v;write();}});
  const target=item.key?el('span',{class:'muted',text:labels[item.key]||item.key}):el('input',{value:item.path,placeholder:'/apps/코드','aria-label':'링크 경로',oninput:e=>{item.path=e.target.value.trim();write();}});
  const to=el('select',{'aria-label':name+' 그룹 이동',onchange:e=>{group.items.splice(i,1);groups[Number(e.target.value)].items.push(item);render();}},...groups.map((g,n)=>{const o=el('option',{value:String(n),text:g.title||'(이름 없음)'});o.selected=g===group;return o;}));
  return el('tr',item.hidden||group.hidden?{class:'menu-hidden'}:{},el('td',{},el('div',{class:'menu-name'},label,tag(item))),el('td',{},target),el('td',{},to),el('td',{},hide(item,name+' 메뉴'),...controls(group.items,i,name)));
}
function render(){
  write();switches=0;
  const used=new Set(groups.flatMap(g=>g.items.map(i=>i.key))),free=data.items.filter(i=>!used.has(i.key));
  holder.replaceChildren(...groups.map((group,n)=>{
    const add=el('select',{'aria-label':(group.title||'그룹')+'에 메뉴 추가',onchange:e=>{if(e.target.value)group.items.push({key:e.target.value});render();}},el('option',{value:'',text:'＋ 메뉴 추가'}),...free.map(i=>el('option',{value:i.key,text:i.label})));
    return el('section',{class:'app-editor-section'+(group.hidden?' menu-hidden':''),'data-menu-group':group.title},
      el('div',{class:'app-editor-section-head'},iconButton(group,n),el('input',{value:group.title,maxlength:'40','aria-label':'그룹 이름',oninput:e=>{group.title=e.target.value;write();}}),tag(group),hide(group,(group.title||'그룹')+' 그룹'),...controls(groups,n,(group.title||'그룹')+' 그룹')),
      el('div',{class:'table-wrap'},el('table',{},el('thead',{},el('tr',{},...['메뉴 이름','기본 메뉴 · 경로','그룹','표시 · 순서'].map(t=>el('th',{text:t})))),el('tbody',{},...group.items.map((item,i)=>row(group,item,i))))),
      el('div',{class:'app-editor-actions'},el('label',{class:'app-editor-adder'},add),button('＋ 링크 추가','업무 앱·목록 링크 추가',()=>{group.items.push({path:'/apps',label:'새 링크'});render();})));
  }),button('＋ 그룹 추가','그룹 추가',()=>{groups.push({title:'새 그룹 '+(groups.length+1),items:[]});render();}),
    button('기본 구성 불러오기','제품 기본 구성을 편집기로 불러오기',()=>{groups=structuredClone(data.defaults);render();}));
}
area.addEventListener('change',()=>{try{const next=JSON.parse(area.value);if(Array.isArray(next)&&next.every(g=>g&&Array.isArray(g.items))){groups=next;render();}}catch(_){/* config-forms reports invalid JSON on save */}});
render();
})();
