/* Dashboard shell: collapsible sidebar, light/dark theme and in-page views.
   Loaded in <head> so the saved theme applies before the first paint.
   Preferences are per browser (localStorage) and fail quietly where storage is unavailable. */
(function(){
  const get=k=>{try{return localStorage.getItem(k)}catch(_){return null}};
  const set=(k,v)=>{try{localStorage.setItem(k,v)}catch(_){}};
  const dark=get('vp-theme')==='dark';
  if(dark)document.documentElement.setAttribute('data-theme','dark');
  const MOON='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>';
  const SUN='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>';
  function paintTheme(){const d=document.documentElement.getAttribute('data-theme')==='dark';
    document.querySelectorAll('[data-theme-toggle]').forEach(b=>{b.innerHTML=d?SUN:MOON;b.setAttribute('aria-label',d?'ნათელი რეჟიმი':'მუქი რეჟიმი')})}
  window.vpShowView=function(name){
    const views=document.querySelectorAll('.view[data-view]');if(!views.length)return;
    if(![...views].some(v=>v.dataset.view===name))name=views[0].dataset.view;
    views.forEach(v=>v.hidden=v.dataset.view!==name);
    document.querySelectorAll('[data-view-link]').forEach(a=>a.classList.toggle('on',a.dataset.viewLink===name));
    const t=document.querySelector(`[data-view-link="${name}"]`);
    const h=document.getElementById('viewTitle'),sub=document.getElementById('viewSub');
    if(h&&t&&t.dataset.title)h.textContent=t.dataset.title;
    if(sub&&t&&t.dataset.sub!==undefined)sub.textContent=t.dataset.sub;
    if(location.hash!=='#'+name)history.replaceState(null,'','#'+name);
    window.dispatchEvent(new CustomEvent('vp:view',{detail:name}));
  };
  document.addEventListener('DOMContentLoaded',()=>{
    const layout=document.querySelector('.layout');
    if(layout&&get('vp-side')==='collapsed')layout.classList.add('collapsed');
    paintTheme();
    document.addEventListener('click',e=>{
      const c=e.target.closest('[data-collapse]');
      if(c&&layout){const on=layout.classList.toggle('collapsed');set('vp-side',on?'collapsed':'open');
        const t=c.querySelector('.txt');if(t)t.textContent=on?'გაშლა':'დამალვა';c.setAttribute('aria-label',on?'გვერდითი მენიუს გაშლა':'გვერდითი მენიუს დამალვა');return}
      const th=e.target.closest('[data-theme-toggle]');
      if(th){const d=document.documentElement.getAttribute('data-theme')==='dark';
        if(d)document.documentElement.removeAttribute('data-theme');else document.documentElement.setAttribute('data-theme','dark');
        set('vp-theme',d?'light':'dark');paintTheme();return}
      const v=e.target.closest('[data-view-link]');
      if(v){e.preventDefault();vpShowView(v.dataset.viewLink);
        const side=document.querySelector('.side.open');if(side){side.classList.remove('open');const s=document.querySelector('.scrim');if(s)s.classList.remove('open')}}
    });
    if(layout&&layout.classList.contains('collapsed'))document.querySelectorAll('[data-collapse] .txt').forEach(t=>t.textContent='გაშლა');
    if(document.querySelector('.view[data-view]'))vpShowView(location.hash.slice(1) || layout?.dataset.defaultView);
  });
})();
