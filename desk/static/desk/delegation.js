// [data-delegation]: the registration of a 대결 (ADR-121). Says at once which processes a chosen delegate cannot open, so that
// nobody relies on a person who cannot do that part. It informs; the registration stays possible.
(()=>{'use strict';
if(window.deskDelegation)return;window.deskDelegation=true;
desk.ready(root=>desk.all(root,'form[data-delegation]').forEach(form=>{
  if(form.dataset.noticing)return;form.dataset.noticing='1';
  const general=form.querySelector('[data-field=delegate_id]'),own=[...form.querySelectorAll('[data-bag=processes]')],notice=form.querySelector('[data-delegation-notice]'),known=new Map();
  const ask=id=>{
    if(!known.has(id))known.set(id,fetch(`/account/delegation?${new URLSearchParams({person:id,...(form.dataset.for?{for:form.dataset.for}:{})})}`,{credentials:'same-origin',headers:{Accept:'application/json'}}).then(r=>r.ok?r.json():null).catch(()=>null));
    return known.get(id);
  };
  const say=(name,names)=>`${name} 님은 ${names.join(', ')} 화면을 볼 권한이 없어 그 업무와 결재를 대신할 수 없습니다.`;
  let turn=0;
  const show=async()=>{
    const mine=++turn,chosen=own.filter(x=>x.value);
    const [all,...each]=await Promise.all([general.value?ask(general.value):null,...chosen.map(x=>ask(x.value))]);
    if(mine!==turn)return;
    // under the general delegate: what the person has to hand over and nobody else was chosen for
    const names=all?all.closed.filter(x=>all.mine.includes(x.key)&&!chosen.some(y=>y.dataset.value===x.key)).map(x=>x.name):[];
    notice.textContent=names.length?`${say(all.name,names)} '프로세스별로 다르게 지정'에서 다른 대결자를 고르거나, 관리자에게 권한을 요청하십시오.`:'';notice.hidden=!names.length;
    own.forEach(x=>{
      const found=each[chosen.indexOf(x)],lacks=found&&found.closed.find(y=>y.key===x.dataset.value),note=x.closest('label').querySelector('.delegation-closed');
      note.textContent=lacks?say(found.name,[lacks.name]):'';note.hidden=!lacks;
    });
  };
  [general,...own].forEach(x=>x.addEventListener('change',show));
}));
})();
