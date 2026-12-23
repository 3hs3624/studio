'use strict';
(()=>{
if(!document.getElementById('process-create'))return;
const read=id=>document.getElementById(id)&&JSON.parse(document.getElementById(id).textContent),graph=read('process-initial-graph'),objects=read('process-drivable')||[],choice=document.getElementById('process-object');
window.buildProcessGraph=()=>JSON.parse(JSON.stringify(objects.find(o=>o.key===choice?.value)?.graph||graph));
})();
