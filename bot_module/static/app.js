/* 节点式对话机器人 · 后台工作台（零构建，原生 JS） */
var S = {
  me: null, csrf: '', schemas: {}, flows: [], settings: null,
  flow: null, graph: null, sel: null, tab: 'prop',
  debug: [], logSessions: [], logSel: null, loginBusy: false
};

function $(id){ return document.getElementById(id); }
function esc(s){
  return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
  });
}
function toast(msg){
  var el = $('toast');
  if (!el) return;
  el.textContent = msg;
  el.classList.add('on');
  clearTimeout(el._t);
  el._t = setTimeout(function(){ el.classList.remove('on'); }, 2200);
}
function api(path, opts){
  opts = opts || {};
  var init = {method: opts.method || 'GET', headers: {}, credentials: 'same-origin', cache: 'no-store'};
  if (opts.body !== undefined){
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(opts.body);
  }
  if (S.csrf) init.headers['X-CSRF'] = S.csrf;
  return fetch(path, init).then(function(r){
    return r.json().catch(function(){ return {ok:false, error:'返回不是 JSON（HTTP '+r.status+'）'}; })
      .then(function(j){ j._status = r.status; return j; });
  });
}
function askDialog(title, html, onOk, okText){
  var d = $('dialog');
  d.innerHTML = '<h3>' + esc(title) + '</h3>' + html +
    '<div class="row"><button class="grey" id="dlgCancel">取消</button>' +
    '<button id="dlgOk">' + esc(okText || '确定') + '</button></div>';
  $('mask').classList.add('open');
  $('dlgCancel').onclick = function(){ $('mask').classList.remove('open'); };
  $('dlgOk').onclick = function(){ $('mask').classList.remove('open'); onOk && onOk(); };
}

/* ---------------------------------------------------------------- 启动 */

function boot(){
  api('/api/me').then(function(me){
    S.me = me;
    S.csrf = me.csrf || '';
    if (me.need_setup || !me.logged_in) return renderLogin();
    startApp();
  }).catch(function(e){
    $('app').innerHTML = '<div class="splash"><div class="login"><h1>连不上后台</h1><p>' + esc(e) + '</p></div></div>';
  });
}

function renderLogin(){
  var setup = S.me && S.me.need_setup;
  $('app').innerHTML = '<div class="splash"><form class="login" id="loginForm">' +
    '<h1>' + (setup ? '先设一个管理员密码' : '进入后台') + '</h1>' +
    '<p>' + (setup ? '密码存进本地 SQLite，以后用它登录。' : '初始化时设过的管理员密码。') + '</p>' +
    '<div class="fld"><label>密码</label><input type="password" id="pwd" placeholder="至少 6 位" autocomplete="current-password"></div>' +
    (setup ? '<div class="fld"><label>再输一次</label><input type="password" id="pwd2" autocomplete="new-password"></div>' : '') +
    '<button style="width:100%" id="loginBtn">' + (setup ? '设置并进入' : '登录') + '</button>' +
    '<p class="hint" style="margin-top:12px">忘了密码：删掉数据目录里的 bot.sqlite3 会清空所有配置，慎用。</p>' +
    '</form></div>';
  $('loginForm').onsubmit = function(e){
    e.preventDefault();
    var pwd = $('pwd').value;
    if (setup && pwd !== $('pwd2').value) return toast('两次输入不一致');
    var path = setup ? '/api/setup' : '/api/login';
    $('loginBtn').disabled = true;
    api(path, {method:'POST', body:{password: pwd}}).then(function(j){
      $('loginBtn').disabled = false;
      if (!j.ok) return toast(j.error || '失败');
      S.csrf = j.csrf || S.csrf;
      api('/api/me').then(function(me){ S.me = me; S.csrf = me.csrf || S.csrf; startApp(); });
    });
  };
  $('pwd').focus();
}

function startApp(){
  api('/api/node-schemas').then(function(j){ S.schemas = j.schemas || {}; route(); });
  api('/api/apis').then(function(j){ S.apis = (j && j.apis) || []; }).catch(function(){ S.apis = []; });
  api('/api/dicts').then(function(j){ S.dicts = (j && j.dicts) || []; }).catch(function(){});
  window.onhashchange = route;
}

function route(){
  var hash = location.hash.replace(/^#\/?/, '');
  var parts = hash.split('/');
  var page = parts[0] || 'flows';
  if (page !== 'apis') closeApiEditor();
  nav(page);
  if (parts[0] === 'editor' && parts[1]) return editorPage(parts[1]);
  if (parts[0] === 'logs') return logsPage();
  if (parts[0] === 'dicts') return dictsPage();
  if (parts[0] === 'apis') return apisPage();
  return flowsPage();
}

function nav(cur){
  if (!S.me || !S.me.logged_in) return;
  if (!$('topbar')){
    var top = document.createElement('div');
    top.className = 'top';
    top.id = 'topbar';
    top.innerHTML = '<div class="brand"><span class="dot">◎</span>节点式对话机器人</div>' +
      '<div class="nav" id="navBox"></div><div class="sp"></div>' +
      '<span class="who" id="whoBox"></span><button class="grey sm" id="logoutBtn">退出登录</button>';
    document.body.insertBefore(top, $('app'));
    $('logoutBtn').onclick = function(){
      api('/api/logout', {method:'POST'}).then(function(){ S.me = null; location.reload(); });
    };
  }
  $('whoBox').textContent = 'v' + (S.me.version || '');
  $('navBox').innerHTML = [['flows','流程'],['apis','接口'],['dicts','数据字典'],['logs','记录与轨迹']].map(function(x){
    return '<a href="#/' + x[0] + '" class="' + (cur === x[0] || (cur === 'editor' && x[0] === 'flows') ? 'on' : '') + '">' + x[1] + '</a>';
  }).join('');
}

/* ---------------------------------------------------------------- 流程列表 + 全局设置 */

function flowsPage(){
  $('app').innerHTML = '<div class="wrap" id="page"></div>';
  Promise.all([api('/api/flows'), api('/api/settings')]).then(function(res){
    S.flows = (res[0] && res[0].flows) || [];
    S.settings = (res[1] && res[1].settings) || {};
    var flowOptions = [{id:'', name:'（不指定，找菜单触发器）'}].concat(res[1].flows || []);
    var rows = S.flows.map(function(f){
      return '<tr>' +
        '<td><b>' + esc(f.name) + '</b>' + (f.description ? '<div class="hint">' + esc(f.description) + '</div>' : '') + '</td>' +
        '<td><span class="hint">' + esc(f.trigger) + '</span></td>' +
        '<td>' + f.node_count + '</td>' +
        '<td><span class="tag ' + (f.is_enabled ? 'on' : 'off') + '">' + (f.is_enabled ? '已启用' : '已停用') + '</span></td>' +
        '<td><span class="hint">' + esc(f.updated_at) + '</span></td>' +
        '<td style="white-space:nowrap">' +
          '<a class="tag" href="#/editor/' + esc(f.id) + '">编辑</a> ' +
          '<button class="grey sm" data-act="dup" data-id="' + esc(f.id) + '">复制</button> ' +
          '<button class="grey sm" data-act="toggle" data-id="' + esc(f.id) + '" data-on="' + (f.is_enabled ? 1 : 0) + '">' + (f.is_enabled ? '停用' : '启用') + '</button> ' +
          '<a class="tag" href="#/logs?flow=' + esc(f.id) + '">日志</a> ' +
          '<button class="danger sm" data-act="del" data-id="' + esc(f.id) + '">删除</button>' +
        '</td></tr>';
    }).join('');

    var st = S.settings || {};
    var setFields = [
      ['welcome','关注欢迎语',''],
      ['unknown','没匹配到任何关键词时回什么','想接管就从流程里配一条「其他话都算」的兜底流程'],
      ['ttl','会话 TTL（秒）','多久不动自动失效'],
      ['http_timeout','接口默认超时（秒）','不超过 4 秒，保微信 5 秒红线'],
    ].map(function(f){
      var long = ['welcome','unknown'].indexOf(f[0]) >= 0;
      return '<div class="fld"><label>' + f[1] + '</label>' +
        (long ? '<textarea data-set="' + f[0] + '">' + esc(st[f[0]] || '') + '</textarea>'
              : '<input data-set="' + f[0] + '" value="' + esc(st[f[0]] || '') + '">') +
        (f[2] ? '<span class="hint">' + f[2] + '</span>' : '') + '</div>';
    }).join('');

    $('page').innerHTML =
      '<div class="card"><div class="card-t"><h3>流程</h3><span class="sp"></span>' +
        '<button id="newFlow">＋ 新建流程</button></div>' +
        '<div class="desc">一条流程＝一张节点图。用户在公众号里发消息，先看落到哪条流程的「开始」，再一步步往下走。</div>' +
        (S.flows.length ? '<table><thead><tr><th>名称</th><th>触发</th><th>节点</th><th>状态</th><th>更新</th><th>操作</th></tr></thead><tbody>' + rows + '</tbody></table>'
          : '<div class="empty"><h3>还没有流程</h3><p>新建一条，「开始」节点会自动加上。</p></div>') +
      '</div>' +
      '<div class="card"><div class="card-t"><h3>全局设置</h3><span class="sp"></span><button id="saveSettings">保存设置</button></div>' +
        '<div class="desc">这些是引擎级开关，对所有流程生效。</div>' +
        '<div class="grid3">' + setFields + '</div>' +
      '</div>';

    $('newFlow').onclick = function(){
      askDialog('新建流程', '<div class="fld"><label>流程名称</label><input id="nfName" placeholder="例如：图书查询"></div>', function(){
        var name = ($('nfName').value || '').trim();
        if (!name) return toast('起个名字');
        api('/api/flows', {method:'POST', body:{name: name}}).then(function(j){
          if (!j.ok) return toast(j.error || '失败');
          location.hash = '#/editor/' + j.flow.id;
        });
      }, '创建');
      setTimeout(function(){ var el = $('nfName'); if (el) el.focus(); }, 60);
    };
    $('saveSettings').onclick = function(){
      var payload = {};
      document.querySelectorAll('[data-set]').forEach(function(el){ payload[el.dataset.set] = el.value; });
      api('/api/settings', {method:'PUT', body:{settings: payload}}).then(function(j){
        if (!j.ok) return toast(j.error || '保存失败');
        toast('设置已保存');
      });
    };
    $('page').addEventListener('click', function(e){
      var b = e.target.closest('[data-act]');
      if (!b) return;
      var id = b.dataset.id;
      if (b.dataset.act === 'del'){
        askDialog('删除流程', '<p>删掉「' + esc((S.flows.filter(function(f){ return f.id === id; })[0] || {}).name || id) + '」？这条流程的会话也会一起清掉，不能恢复。</p>', function(){
          api('/api/flows/' + id, {method:'DELETE'}).then(function(j){
            if (!j.ok) return toast(j.error || '失败');
            toast('已删除'); route();
          });
        }, '删除');
      } else if (b.dataset.act === 'dup'){
        api('/api/flows/' + id + '/duplicate', {method:'POST'}).then(function(j){
          if (!j.ok) return toast(j.error || '失败');
          toast('已复制'); route();
        });
      } else if (b.dataset.act === 'toggle'){
        api('/api/flows/' + id, {method:'PUT', body:{is_enabled: b.dataset.on !== '1'}}).then(function(j){
          if (!j.ok) return toast(j.error || '失败');
          route();
        });
      }
    });
  });
}

/* ---------------------------------------------------------------- 接口页 */

function apisPage(){
  $('app').innerHTML = '<div class="wrap" id="page"></div>';
  api('/api/apis').then(function(j){
    S.apis = (j && j.apis) || [];
    var rows = S.apis.map(function(a){
      return '<tr>' +
        '<td><b>' + esc(a.name) + '</b></td>' +
        '<td><span class="tag">' + esc(a.method) + '</span></td>' +
        '<td><code>' + esc(a.url) + '</code></td>' +
        '<td>' + Object.keys(a.extract_map || {}).length + '</td>' +
        '<td><span class="hint">' + esc(a.sample_at || '还没拉过') + '</span></td>' +
        '<td style="white-space:nowrap">' +
          '<button class="grey sm" data-act="apiEdit" data-id="' + esc(a.id) + '">编辑</button> ' +
          '<button class="grey sm" data-act="apiDup" data-id="' + esc(a.id) + '">复制</button> ' +
          '<button class="danger sm" data-act="apiDel" data-id="' + esc(a.id) + '">删除</button>' +
        '</td></tr>';
    }).join('');
    $('page').innerHTML =
      '<div class="card"><div class="card-t"><h3>接口</h3><span class="sp"></span>' +
        '<button id="newApi">＋ 新建接口</button></div>' +
        '<div class="desc">一个接口在这里定义一次：地址、方法、参数、请求头、默认取哪些字段。流程里的「取数据」「列表」节点只挑用哪个接口——接口改这里一处，用到它的节点全都跟着变。</div>' +
        (S.apis.length
          ? '<table><thead><tr><th>名称</th><th>方法</th><th>地址</th><th>默认取字段</th><th>上次拉取</th><th>操作</th></tr></thead><tbody>' + rows + '</tbody></table>'
          : '<div class="empty"><h3>还没有接口</h3><p>新建一个，填地址后点「用力拉一次」，返回的 JSON 会一直存着，点字段就能加进取字段。</p></div>') +
      '</div>';

    $('newApi').onclick = function(){ openApiEditor(null); };
    $('page').querySelectorAll('[data-act]').forEach(function(b){
      b.onclick = function(){
        var act = b.dataset.act, aid = b.dataset.id;
        if (act === 'apiEdit'){
          api('/api/apis/' + aid).then(function(r){
            if (!r.ok) return toast(r.error || '读不出来');
            var a = r.api;
            if (a.sample) PROBE[a.id] = {text: a.sample.text || '', leaves: a.sample.leaves || [],
                                         paths: a.sample.paths || [], varsRaw: ''};
            openApiEditor(a);
          });
        } else if (act === 'apiDup'){
          api('/api/apis/' + aid).then(function(r){
            if (!r.ok) return toast(r.error || '读不出来');
            var a = r.api;
            delete a.id;
            a.name = (a.name || '') + ' 副本';
            a.sample = null;
            openApiEditor(a);
          });
        } else if (act === 'apiDel'){
          askDialog('删除接口', '<p>删掉这个接口？引用它的节点会变成没接口可用。</p>', function(){
            api('/api/apis/' + aid, {method: 'DELETE'}).then(function(){ apisPage(); toast('已删除'); });
          }, '删除');
        }
      };
    });
  });
}

/* ---------------------------------------------------------------- 编排器 */

var DRAG = null;

function editorPage(id){
  $('app').innerHTML = '<div id="page"></div>';
  Promise.all([api('/api/flows/' + id), api('/api/settings'), api('/api/flows')]).then(function(res){
    if (!res[0].ok) { toast(res[0].error || '流程不存在'); location.hash = '#/flows'; return; }
    S.flow = res[0].flow;
    S.graph = normalizeGraph(res[0].flow.graph);
    S.settings = (res[1] && res[1].settings) || {};
    S.flows = (res[2] && res[2].flows) || [];
    S.sel = null; S.tab = 'prop'; S.debug = [];
    renderEditor();
  });
}

function normalizeGraph(g){
  g = g || {};
  g.nodes = g.nodes || {};
  Object.keys(g.nodes).forEach(function(nid){
    var n = g.nodes[nid];
    n.outputs = n.outputs || {};
  });
  if (!g.start_node && g.nodes && Object.keys(g.nodes).length) g.start_node = Object.keys(g.nodes)[0];
  layoutMissing(g);
  return g;
}

/* 一个节点往下能走到哪些节点（跨流程的 @xxx 不算） */
function outTargets(n){
  var out = [];
  function push(v){
    if (v && typeof v === 'string' && v.charAt(0) !== '@' && v !== 'back' && v !== 'none') out.push(v);
  }
  Object.keys(n.outputs || {}).forEach(function(k){ push(n.outputs[k]); });
  var cfg = n.config || {};
  if (n.type === 'menu') (cfg.items || []).forEach(function(it){ push(it.next); });
  if (n.type === 'condition'){
    (cfg.rules || []).forEach(function(r){ push(r.target); });
    push(cfg.default_next);
  }
  return out;
}

/* 没摆过位置的节点，按「顺着连线走」的层数自动摆，别按文件里的先后瞎摆 */
function layoutMissing(g){
  var ids = Object.keys(g.nodes);
  var missing = ids.filter(function(id){ return !g.nodes[id].ui; });
  if (!missing.length) return;
  var depth = {}, seen = {}, q = [];
  var start = g.start_node || ids[0];
  if (start && g.nodes[start]) { depth[start] = 0; seen[start] = 1; q.push(start); }
  while (q.length){
    var id = q.shift();
    outTargets(g.nodes[id]).forEach(function(t){
      if (g.nodes[t] && !seen[t]) { seen[t] = 1; depth[t] = depth[id] + 1; q.push(t); }
    });
  }
  var tail = 0;
  ids.forEach(function(id){ if (depth[id] > tail) tail = depth[id]; });
  ids.forEach(function(id){
    if (seen[id]) return;
    tail += 1;                // 没连上的节点单独排到后面，不插进主链
    depth[id] = tail; seen[id] = 1;
  });
  var row = {};
  ids.forEach(function(id){
    var n = g.nodes[id];
    if (!n.ui){
      var d = depth[id] || 0;
      row[d] = (row[d] || 0) + 1;
      n.ui = {x: 60 + d * 250, y: 60 + (row[d] - 1) * 150};
    }
  });
}

function nodeTitle(n){
  if (!n) return '';
  if (n.title) return n.title;
  var label = (S.schemas[n.type] || {}).label || n.type;
  var cfg = n.config || {};
  var extra = cfg.pattern || cfg.url || cfg.prompt || cfg.template || '';
  return label + (extra ? '：' + String(extra).slice(0, 12) : '');
}

function nodeSummary(n){
  var cfg = n.config || {};
  if (n.type === 'trigger') return ({exact:'＝ ', contains:'包含 ', regex:'正则 ', menu:'菜单指令', any:'任意消息'}[cfg.match_type || 'exact'] || '') + (cfg.pattern || '');
  if (n.type === 'ask') return (cfg.prompt || '') + (cfg.save_to ? ' → ' + cfg.save_to : '');
  if (n.type === 'reply') return (cfg.template || '').replace(/\n/g, ' ');
  if (n.type === 'http') return (cfg.method || 'GET') + ' ' + (cfg.url || '');
  if (n.type === 'list') return (cfg.url || '') + ' · ' + (cfg.size || 10) + ' 条/页' + (cfg.page_param ? '' : '（本地翻页）');
  if (n.type === 'menu') return ((cfg.items || []).length) + ' 项：' + (cfg.items || []).map(function(x){ return x.label || ''; }).slice(0, 3).join(' / ');
  if (n.type === 'condition') return ((cfg.rules || []).length) + ' 条规则';
  if (n.type === 'end') return cfg.clear_vars ? '清空变量并结束' : '结束';
  return '';
}

function renderEditor(){
  var g = S.graph;
  var groups = [['', ['trigger', 'ask', 'condition', 'http', 'reply', 'end']], ['进阶', ['list', 'menu']]];
  var palette = groups.map(function(gr){
    var items = gr[1].filter(function(t){ return S.schemas[t]; }).map(function(t){
      var s = S.schemas[t];
      return '<div class="pal" data-type="' + t + '"><span class="ico">' + esc(s.label.slice(0, 1)) + '</span>' +
        '<span class="ptxt"><b>' + esc(s.label) + '</b><span class="sub">' + esc(s.desc || '') + '</span></span></div>';
    }).join('');
    if (!items) return '';
    return (gr[0] ? '<div class="palgroup-t">' + gr[0] + '</div>' : '') + '<div class="palgroup">' + items + '</div>';
  }).join('');

  $('page').innerHTML =
    '<div class="toolbar" style="margin:0 0 8px">' +
      '<a class="tag" href="#/flows">← 返回列表</a>' +
      '<input class="name" id="flowName" value="' + esc(S.flow.name) + '" placeholder="流程名称">' +
      '<label class="row" style="gap:6px"><input type="checkbox" id="flowEnabled" style="width:auto" ' + (S.flow.is_enabled ? 'checked' : '') + '> <span class="hint">启用</span></label>' +
      '<span class="sp" style="flex:1"></span>' +
      '<button class="grey" id="btnValidate">静态校验</button>' +
      '<button class="grey" id="btnLayout">自动排版</button>' +
      '<button id="btnSave">保存</button>' +
      '<span class="hint" id="saveHint"></span>' +
    '</div>' +
    '<div class="work">' +
      '<div class="panel pal-panel"><div class="panel-h">节点库</div><div class="panel-b"><div class="palette">' + palette + '</div>' +
        '<p class="hint pal-tip">点一下加到画布，再在右边填内容。</p></div></div>' +
      '<div class="panel canvas-wrap"><div class="panel-h">画布 <span class="hint" id="graphHint"></span>' +
        '<span style="flex:1"></span><button class="mini" id="btnDrawer" title="收起 / 展开右侧面板">⇔</button></div>' +
        '<div class="canvas" id="canvas"><div class="canvas-inner" id="canvasInner"><svg class="edges" id="edges"></svg></div></div></div>' +
      '<div class="panel drawer-panel"><div class="tabs"><button data-tab="prop" class="on" id="tabProp">节点属性</button>' +
        '<button data-tab="debug" id="tabDebug">模拟调试</button></div>' +
        '<div class="panel-b" id="drawer" style="padding:0;display:flex;flex-direction:column"></div></div>' +
    '</div>';

  $('tabProp').onclick = function(){ S.tab = 'prop'; renderEditor(); };
  $('tabDebug').onclick = function(){ S.tab = 'debug'; renderEditor(); };
  $('btnValidate').onclick = function(){
    var btn = $('btnValidate');
    btn.disabled = true;
    api('/api/validate', {method:'POST', body:{graph: S.graph}}).then(function(j){
      btn.disabled = false;
      var p = j.problems || [];
      $('graphHint').textContent = p.length ? ('有 ' + p.length + ' 个问题') : '配置校验通过';
      if (!p.length) return toast('校验通过');
      askDialog('静态校验没通过', '<ul style="margin:8px 0 0 18px;line-height:1.9">' +
        p.map(function(x){ return '<li>' + esc(x) + '</li>'; }).join('') + '</ul>', null, '知道了');
    });
  };
  $('btnLayout').onclick = function(){
    autoLayout();
    renderEditor();
  };
  $('btnSave').onclick = saveFlow;
  $('btnDrawer').onclick = function(){
    var work = document.querySelector('.work');
    if (work) work.classList.toggle('nodrawer');
    renderCanvas();
  };
  document.querySelector('.palette').addEventListener('click', function(e){
    var p = e.target.closest('.pal');
    if (!p) return;
    addNode(p.dataset.type);
  });
  renderCanvas();
  renderDrawer();
}

function saveFlow(cb){
  var body = {
    name: ($('flowName').value || '').trim() || '未命名流程',
    is_enabled: $('flowEnabled').checked,
    graph: S.graph
  };
  var btn = $('btnSave');
  if (btn){ btn.disabled = true; }
  api('/api/flows/' + S.flow.id, {method:'PUT', body: body}).then(function(j){
    if (btn) btn.disabled = false;
    if (!j.ok){
      toast(j.error || '保存失败');
      if (j.problems) $('graphHint').textContent = '有 ' + j.problems.length + ' 个问题';
      return;
    }
    S.flow = j.flow;
    S.graph = normalizeGraph(j.flow.graph);
    if (cb) cb();
    else { $('saveHint').textContent = '已保存 ' + new Date().toLocaleTimeString(); toast('已保存'); }
  });
}

function addNode(type){
  var g = S.graph;
  var n = 1;
  while (g.nodes['n_' + type + '_' + n]) n++;
  var id = 'n_' + type + '_' + n;
  g.nodes[id] = {
    type: type, title: (S.schemas[type] || {}).label || type,
    config: defaultConfig(type), outputs: type === 'end' ? {} : {next: ''},
    ui: {x: 46 + (Object.keys(g.nodes).length % 2) * 250, y: 50 + Math.floor(Object.keys(g.nodes).length / 2) * 122}
  };
  if (type === 'condition') g.nodes[id].config.default_next = '';
  if (!g.start_node) g.start_node = id;
  S.sel = id;
  renderEditor();
}

function defaultConfig(type){
  var s = S.schemas[type] || {};
  var cfg = {};
  (s.fields || []).forEach(function(f){
    if (f.default !== undefined) cfg[f.key] = f.default;
  });
  if (type === 'menu') cfg.items = [{key:'1', label:'', next:''}];
  if (type === 'condition') cfg.rules = [{field:'{{vars.x}}', op:'==', value:'', target:''}];
  if (type === 'http') cfg.extract_map = {};
  return cfg;
}

function autoLayout(){
  var g = S.graph;
  var layers = [], seen = {}, queue = [[g.start_node, 0]];
  while (queue.length){
    var cur = queue.shift(), id = cur[0], depth = cur[1];
    if (!id || seen[id] || !g.nodes[id]) continue;
    seen[id] = 1;
    layers[depth] = layers[depth] || [];
    layers[depth].push(id);
    var n = g.nodes[id], kids = [];
    Object.keys(n.outputs || {}).forEach(function(k){ if (n.outputs[k]) kids.push([n.outputs[k], depth + 1]); });
    if (n.type === 'menu') (n.config.items || []).forEach(function(it){ if (it.next) kids.push([it.next, depth + 1]); });
    if (n.type === 'condition'){
      (n.config.rules || []).forEach(function(r){ if (r.target) kids.push([r.target, depth + 1]); });
      if (n.config.default_next) kids.push([n.config.default_next, depth + 1]);
    }
    queue = queue.concat(kids);
  }
  var orphans = Object.keys(g.nodes).filter(function(id){ return !seen[id]; });
  if (orphans.length) layers[0] = (layers[0] || []).concat(orphans);

  // 画布只有这么宽，列数按可视宽度算，放不下就折到下一带
  var cw = ($('canvas') || {clientWidth: 900}).clientWidth || 900;
  var cols = Math.max(1, Math.floor((cw - 30) / 250));
  var maxDepth = layers.length - 1, bandTop = 50, band = 0;
  for (var d = 0; d <= maxDepth; d++){
    var ids = layers[d] || [];
    if (!ids.length) continue;
    var b = Math.floor(d / cols);
    if (b > band) band = b;
  }
  var bandRows = {};
  for (var dd = 0; dd <= maxDepth; dd++){
    var bb = Math.floor(dd / cols);
    bandRows[bb] = Math.max(bandRows[bb] || 0, (layers[dd] || []).length);
  }
  var top = 50;
  Object.keys(bandRows).map(Number).sort(function(a, b){ return a - b; }).forEach(function(bi){
    bandRows[bi] = {top: top, h: bandRows[bi] * 122 + 34};
    top += bandRows[bi].h;
  });
  for (var d2 = 0; d2 <= maxDepth; d2++){
    (layers[d2] || []).forEach(function(id, i){
      var bandIdx = Math.floor(d2 / cols);
      var colIdx = d2 % cols;
      if (bandIdx % 2 === 1) colIdx = cols - 1 - colIdx;   // 蛇形：奇数带回着走，连线不飞回头
      g.nodes[id].ui = {x: 46 + colIdx * 250, y: bandRows[bandIdx].top + i * 122};
    });
  }
}

function renderCanvas(){
  var g = S.graph, inner = $('canvasInner');
  if (!inner) return;
  var cards = Object.keys(g.nodes).map(function(id){
    var n = g.nodes[id];
    var isStart = id === g.start_node;
    var hasOut = Object.keys(n.outputs || {}).some(function(k){ return !!n.outputs[k]; }) ||
      (n.type === 'menu' && (n.config.items || []).some(function(i){ return !!i.next; })) ||
      (n.type === 'condition' && ((n.config.rules || []).some(function(r){ return !!r.target; }) || !!n.config.default_next));
    return '<div class="node' + (S.sel === id ? ' sel' : '') + '" data-id="' + esc(id) + '" ' +
      'style="left:' + (n.ui.x || 60) + 'px;top:' + (n.ui.y || 60) + 'px">' +
      '<div class="port in"></div><div class="port out' + (hasOut ? '' : ' off') + '"></div>' +
      '<div class="nt"><span class="nb t-' + esc(n.type) + '">' + esc((S.schemas[n.type] || {}).label || n.type) + '</span>' +
      (isStart ? '<span class="tag on">入口</span>' : '') +
      '<span style="margin-left:auto;color:#aab3c0;font-size:11px">' + esc(id.replace(/^n_/, '')) + '</span></div>' +
      '<div class="ns">' + esc(nodeTitle(n)) + '<br>' + esc(nodeSummary(n)) + '</div>' +
    '</div>';
  }).join('');
  inner.querySelectorAll('.node').forEach(function(el){ el.remove(); });
  inner.insertAdjacentHTML('beforeend', cards);
  var maxX = 0, maxY = 0;
  Object.keys(g.nodes).forEach(function(id){
    var n = g.nodes[id];
    maxX = Math.max(maxX, (n.ui.x || 60) + 230);
    maxY = Math.max(maxY, (n.ui.y || 60) + 130);
  });
  var box = $('canvas');
  inner.style.width = Math.max(maxX, (box ? box.clientWidth : 0) - 4) + 'px';
  inner.style.height = Math.max(maxY, (box ? box.clientHeight : 0) - 4) + 'px';
  drawEdges();
  inner.querySelectorAll('.node').forEach(function(el){
    el.addEventListener('pointerdown', onNodeDown);
  });
}

function drawEdges(){
  var g = S.graph, svg = $('edges');
  if (!svg) return;
  var parts = [];
  function anchor(id){
    var n = g.nodes[id];
    if (!n) return null;
    var x = n.ui.x || 60, y = n.ui.y || 60;
    return {out: [x + 196, y + 44], inp: [x, y + 44]};
  }
  function line(from, to, dashed){
    var a = anchor(from), b = anchor(to);
    if (!a || !b) return;
    var mx = (a.out[0] + b.inp[0]) / 2;
    parts.push('<path d="M' + a.out[0] + ' ' + a.out[1] + ' C' + mx + ' ' + a.out[1] + ' ' + mx + ' ' + b.inp[1] +
      ' ' + b.inp[0] + ' ' + b.inp[1] + '" fill="none" stroke="' + (dashed ? '#c3ccda' : '#07c160') +
      '" stroke-width="1.8"' + (dashed ? ' stroke-dasharray="5 4"' : '') + '/>');
  }
  Object.keys(g.nodes).forEach(function(id){
    var n = g.nodes[id];
    Object.keys(n.outputs || {}).forEach(function(k){
      if (n.outputs[k]) line(id, n.outputs[k], k !== 'next');
    });
    if (n.type === 'menu') (n.config.items || []).forEach(function(it){ if (it.next) line(id, it.next, false); });
    if (n.type === 'condition'){
      (n.config.rules || []).forEach(function(r){ if (r.target) line(id, r.target, false); });
      if (n.config.default_next) line(id, n.config.default_next, true);
    }
  });
  svg.innerHTML = parts.join('');
}

function onNodeDown(e){
  if (e.target.closest('.port')) return;
  var el = e.target.closest('.node');
  var id = el.dataset.id;
  S.sel = id;
  document.querySelectorAll('.node').forEach(function(x){ x.classList.toggle('sel', x.dataset.id === id); });
  renderDrawer();
  var n = S.graph.nodes[id];
  var startX = e.clientX, startY = e.clientY, ox = n.ui.x || 0, oy = n.ui.y || 0;
  DRAG = {id: id};
  el.setPointerCapture && el.setPointerCapture(e.pointerId);
  function move(ev){
    n.ui.x = Math.max(0, ox + ev.clientX - startX);
    n.ui.y = Math.max(0, oy + ev.clientY - startY);
    el.style.left = n.ui.x + 'px';
    el.style.top = n.ui.y + 'px';
    drawEdges();
  }
  function up(){
    window.removeEventListener('pointermove', move);
    window.removeEventListener('pointerup', up);
    DRAG = null;
  }
  window.addEventListener('pointermove', move);
  window.addEventListener('pointerup', up);
}

/* ---------- 右侧抽屉 ---------- */

function renderDrawer(){
  var box = $('drawer');
  if (!box) return;
  var ae = $('apied');
  if (ae && !ae.hidden){ ae.hidden = true; ae.innerHTML = ''; }
  $('tabProp').classList.toggle('on', S.tab === 'prop');
  $('tabDebug').classList.toggle('on', S.tab === 'debug');
  if (S.tab === 'debug') return renderDebug(box);
  if (!S.sel || !S.graph.nodes[S.sel]){
    box.innerHTML = '<div class="empty"><h3>未选中节点</h3><p>点画布上的卡片就能改配置。</p></div>';
    return;
  }
  var id = S.sel, n = S.graph.nodes[id], schema = S.schemas[n.type] || {};
  var cfg = n.config || {};
  var allFields = schema.fields || [];
  var isApi = (n.type === 'http' || n.type === 'list');
  var fields = allFields.filter(function(f){
                       return !f.adv && !(isApi && API_KEYS.indexOf(f.key) >= 0);
                     })
                     .map(function(f){ return fieldHtml(f, cfg[f.key], id); }).join('');
  var advFields = allFields.filter(function(f){ return f.adv; })
                           .map(function(f){ return fieldHtml(f, cfg[f.key], id); }).join('');

  box.innerHTML = '<div class="form">' +
    '<div class="fld"><label>节点标题</label><input data-cfg="title" value="' + esc(n.title || '') + '"></div>' +
    '<div class="row" style="justify-content:space-between;margin-bottom:8px">' +
      '<span class="tag">' + esc(schema.label || n.type) + ' · ' + esc(id) + '</span>' +
      '<span>' + (id === S.graph.start_node ? '<span class="tag on">入口</span> ' : '<button class="grey sm" data-act="setStart">设为入口</button> ') +
      '<button class="danger sm" data-act="delNode">删除</button></span>' +
    '</div>' +
    apiSummaryHtml(n, id) +
    fields +
    outputsHtml(n, id) +
    (advFields ? '<details class="advbox"><summary>高级设置</summary>' + advFields + '</details>' : '') +
    '</div>';
  bindForm(id);
}

function fieldHtml(f, value, id){
  var v = value === undefined || value === null ? '' : value;
  if (f.type === 'textarea'){
    return '<div class="fld"><label>' + esc(f.label) + '</label><textarea data-cfg="' + f.key + '">' + esc(v) + '</textarea>' +
      (f.hint ? '<span class="hint">' + esc(f.hint) + '</span>' : '') + chipsHtml(f.key) + '</div>';
  }
  if (f.type === 'text'){
    return '<div class="fld"><label>' + esc(f.label) + '</label><input data-cfg="' + f.key + '" value="' + esc(v) + '">' +
      (f.hint ? '<span class="hint">' + esc(f.hint) + '</span>' : '') + chipsHtml(f.key) + '</div>';
  }
  if (f.type === 'number'){
    return '<div class="fld"><label>' + esc(f.label) + '</label><input type="number" data-cfg="' + f.key + '" value="' + esc(v) + '"></div>';
  }
  if (f.type === 'select'){
    return '<div class="fld"><label>' + esc(f.label) + '</label><select data-cfg="' + f.key + '">' +
      (f.options || []).map(function(o){
        return '<option value="' + esc(o[0]) + '"' + (String(v) === String(o[0]) ? ' selected' : '') + '>' + esc(o[1]) + '</option>';
      }).join('') + '</select></div>';
  }
  if (f.type === 'switch'){
    return '<div class="fld"><label style="display:flex;gap:8px;align-items:center">' +
      '<input type="checkbox" data-cfg="' + f.key + '" style="width:auto"' + (v ? ' checked' : '') + '> ' + esc(f.label) + '</label></div>';
  }
  if (f.type === 'apivars'){
    var cfgAll = ((S.graph.nodes[id] || {}).config) || {};
    var apiNow = cfgAll.api_id ? apiById(cfgAll.api_id) : null;
    var defs = (apiNow && apiNow.params) || [];
    var vals = (v && typeof v === 'object' && !Array.isArray(v)) ? v : {};
    var head = '<div class="fld"><label>' + esc(f.label) + '</label>';
    if (!apiNow) return head + '<span class="hint">先在上面挑一个接口，这个接口要的变量会出现在这里。</span></div>';
    if (!defs.length) return head + '<span class="hint">这个接口还没声明变量。要传的话去「接口」页 →「变量」页签里加。</span></div>';
    var rows = defs.map(function(d){
      var nm = String(d.name || '');
      var cur = vals[nm];
      return '<div class="prow">' +
        '<span class="pn" title="' + esc(d.label || nm) + '">' + esc(nm) +
          (d.label ? '<i>' + esc(d.label) + '</i>' : '') + '</span>' +
        '<input data-pval="' + esc(nm) + '" value="' + esc(cur == null ? '' : cur) + '" placeholder="' +
          esc(d.default ? ('不填就用 ' + d.default) : '给个值，或点下面芯片插变量') + '">' +
        '</div>';
    }).join('');
    return head + '<div class="pvlist" data-pvals="1">' + rows + '</div>' +
      chipsHtml('param_values') +
      (f.hint ? '<span class="hint">' + esc(f.hint) + '</span>' : '') + '</div>';
  }
  if (f.type === 'api'){
    var opts = ['<option value="">（还没选接口）</option>'].concat((S.apis || []).map(function(a){
      return '<option value="' + esc(a.id) + '"' + (String(v) === String(a.id) ? ' selected' : '') + '>' +
        esc(a.name) + '（' + esc(a.method) + '）</option>';
    }));
    return '<div class="fld"><label>' + esc(f.label) + '</label><select data-cfg="' + f.key + '">' + opts.join('') +
      '</select>' + (f.hint ? '<span class="hint">' + esc(f.hint) + '</span>' : '') + '</div>';
  }
  if (f.type === 'kv'){
    var rows = Object.keys(v || {}).map(function(k){
      return kvRow(k, v[k]);
    }).join('');
    return '<div class="fld"><label>' + esc(f.label) + '</label><div data-kv="' + f.key + '">' + rows + '</div>' +
      '<button class="grey sm" data-act="addKv" style="align-self:flex-start">＋ 加一行</button>' +
      (f.hint ? '<span class="hint">' + esc(f.hint) + '</span>' : '') + '</div>';
  }
  if (f.type === 'json'){
    return '<div class="fld"><label>' + esc(f.label) + '</label><textarea data-cfg="' + f.key + '" placeholder=\'{"a":1}\'>' +
      esc(typeof v === 'string' ? v : JSON.stringify(v || {}, null, 2)) + '</textarea>' +
      (f.hint ? '<span class="hint">' + esc(f.hint) + '</span>' : '') + '</div>';
  }
  if (f.type === 'items'){
    var items = (v || []).map(function(it){ return itemRow(it); }).join('');
    return '<div class="fld"><label>菜单项</label><div data-items="1">' + items + '</div>' +
      '<button class="grey sm" data-act="addItem" style="align-self:flex-start">＋ 加一项</button>' +
      '<span class="hint">左边是用户回复的序号，中间是显示文字，右边是点了去哪。</span></div>';
  }
  if (f.type === 'rules'){
    var rules = (v || []).map(function(r){ return ruleRow(r); }).join('');
    return '<div class="fld"><label>分支规则</label><div data-rules="1">' + rules + '</div>' +
      '<button class="grey sm" data-act="addRule" style="align-self:flex-start">＋ 加一条</button>' +
      '<span class="hint">从上往下判断，命中第一条就走它；都不中走下面「都不命中时去」。</span></div>';
  }
  if (f.type === 'node'){
    return '<div class="fld"><label>' + esc(f.label) + '</label>' + nodeSelect('cfg:' + f.key, v) + '</div>';
  }
  return '';
}

function chipsHtml(key){
  var vars = [];
  Object.keys(S.graph.nodes).forEach(function(id){
    var n = S.graph.nodes[id];
    if (n.type === 'ask' && n.config.save_to) vars.push(n.config.save_to);
    if (n.type === 'http') Object.keys(n.config.extract_map || {}).forEach(function(k){ vars.push(k); });
  });
  vars = vars.filter(function(v, i){ return v && vars.indexOf(v) === i; });
  var chips = ['{{msg.text}}', '{{user.id}}'].concat(vars.map(function(v){ return '{{vars.' + v + '}}'; }));
  var keyVar = vars[0] || 'city';
  var dictChips = (S.dicts || []).slice(0, 8).map(function(d){
    var code = '{{dict.' + d.name + '[vars.' + keyVar + ']}}';
    return '<button class="chip dict" data-chip="' + esc(code) + '" type="button" ' +
      'title="查字典「' + esc(d.name) + '」，键默认用 vars.' + keyVar + '">🗂 ' + esc(d.name) + '</button>';
  }).join('');
  var menu = '<div class="chips" hidden>' + chips.slice(0, 10).map(function(c){
    return '<button class="chip" data-chip="' + esc(c) + '" type="button">' + esc(c) + '</button>';
  }).join('') + (dictChips ? '<span class="chipdiv">字典</span>' + dictChips : '') + '</div>';
  return '<div class="varbar"><button class="varbtn" type="button">＋ 插入变量</button>' + menu + '</div>';
}

function kvRow(k, v, ph){
  ph = ph || ['变量名', '返回里的路径，如 data.total'];
  return '<div class="kvrow"><input class="k" value="' + esc(k || '') + '" placeholder="' + esc(ph[0]) + '">' +
    '<input class="v" value="' + esc(v || '') + '" placeholder="' + esc(ph[1]) + '">' +
    '<button class="mini" data-act="delRow" type="button">×</button></div>';
}

/* 接口编辑页的行：删除按钮自带 data-aedel，加行时才能直接绑上 */
function aeKvRow(k, v, ph){
  ph = ph || ['名称', '值'];
  return '<div class="kvrow"><input class="k" value="' + esc(k || '') + '" placeholder="' + esc(ph[0]) + '">' +
    '<input class="v" value="' + esc(v || '') + '" placeholder="' + esc(ph[1]) + '">' +
    '<button class="mini" data-aedel type="button">×</button></div>';
}

/* 不同键值区用不同的占位提示，照着 Apifox 那栏的意思来 */
var KV_PH = {
  query: ['参数名', '值，如 大同（可用 {{vars.x}}）'],
  headers: ['请求头名', '值，如 application/json'],
  body: ['参数名', '值，如 大同'],
  extract_map: ['变量名', '返回里的路径，如 data.total']
};

function itemRow(it){
  it = it || {};
  return '<div class="itemrow"><input class="k" value="' + esc(it.key || '') + '" placeholder="序号">' +
    '<input class="l" value="' + esc(it.label || '') + '" placeholder="显示文字">' +
    nodeSelect('item', it.next) +
    '<button class="mini" data-act="delRow" type="button">×</button></div>';
}

function ruleRow(r){
  r = r || {};
  var ops = ['==','!=','contains','not_contains','regex','empty','not_empty','>','<','in'];
  return '<div class="rulerow">' +
    '<input class="f" value="' + esc(r.field || '') + '" placeholder="判断什么，如 vars.x">' +
    '<select class="o">' + ops.map(function(o){ return '<option' + (r.op === o ? ' selected' : '') + '>' + o + '</option>'; }).join('') + '</select>' +
    '<input class="v" value="' + esc(r.value || '') + '" placeholder="比什么">' +
    nodeSelect('rule', r.target) +
    '<button class="mini" data-act="delRow" type="button">×</button></div>';
}

function nodeSelect(cls, value){
  var opts = ['<option value=""' + (!value ? ' selected' : '') + '>（还没接）</option>',
    '<option value="back"' + (value === 'back' ? ' selected' : '') + '>↩ 回到上一个提问（同一条流程里）</option>'];
  Object.keys(S.graph.nodes).forEach(function(id){
    if (id === S.sel) return;
    opts.push('<option value="' + esc(id) + '"' + (value === id ? ' selected' : '') + '>' + esc(nodeTitle(S.graph.nodes[id])) + '（' + esc(id) + '）</option>');
  });
  var others = (S.flows || []).filter(function(f){ return f.id !== (S.flow || {}).id; });
  if (others.length){
    opts.push('<optgroup label="去另一条流程的入口">');
    others.forEach(function(f){
      var v = '@' + f.id;
      opts.push('<option value="' + esc(v) + '"' + (value === v ? ' selected' : '') + '>→ ' + esc(f.name) + '</option>');
    });
    opts.push('</optgroup>');
  }
  return '<select class="' + cls + '">' + opts.join('') + '</select>';
}

/* ---------------------------------------------------------------- 接口库
   接口在这里定义一次：地址 / 方法 / 参数 / 请求头 / 取字段 / 示例数据。
   流程里的「取数据」「列表」节点只挑用哪个接口，不再在节点里编辑接口。 */

var PROBE = {};   /* 接口 id -> {text, leaves, paths, varsRaw}：拉过一次就留着 */
var AE = null;    /* 正在编辑的接口对象 */

var API_KEYS = ['method', 'url', 'query', 'headers', 'body', 'body_raw', 'timeout', 'cache_ttl', 'extract_map'];

function apiById(id){
  var hit = null;
  (S.apis || []).forEach(function(a){ if (a.id === id) hit = a; });
  return hit;
}

function apiSummaryHtml(n, id){
  if (n.type !== 'http' && n.type !== 'list') return '';
  var c = n.config || {};
  var cnt = function(m){ return Object.keys(m || {}).filter(function(k){ return !!String(k).trim(); }).length; };
  var bits = [];
  var a = c.api_id ? apiById(c.api_id) : null;
  if (a){
    bits.push('<span class="tag on">接口</span>');
    bits.push('<b>' + esc(a.name) + '</b>');
    bits.push('<span class="tag">' + esc(a.method || 'GET') + '</span>');
    bits.push('<code>' + esc(a.url || '') + '</code>');
  } else if (c.url){
    bits.push('<span class="tag off">还没挂到接口上</span>');
    bits.push('<code>' + esc(c.url) + '</code>');
  } else {
    bits.push('<span class="hint">还没选接口</span>');
  }
  bits.push('<span class="tag">取字段 ' + cnt(c.extract_map) + '</span>');
  return '<div class="fld"><label>当前接口</label>' +
    '<div class="apisum">' + bits.join('') + '</div>' +
    (a ? '<button class="grey sm" data-act="apiopen" type="button" style="align-self:flex-start">✏️ 去改这个接口</button>' : '') +
    '<span class="hint">接口在顶部「接口」页里统一维护，这里只管挑哪个、取哪几个字段。</span></div>';
}

/* ---- 接口编辑页（全屏） */

function openApiEditor(api){
  AE = api || {name: '', method: 'GET', url: '', query: {}, headers: {}, body: {},
               body_raw: '', timeout: 4, cache_ttl: 0, extract_map: {}, sample: null, _new: true};
  AE.query = AE.query || {};
  AE.headers = AE.headers || {};
  AE.body = AE.body || {};
  AE.extract_map = AE.extract_map || {};
  if (AE.id) delete AE._new;
  var box = $('apied');
  var tabs = [['query', '查询参数'], ['headers', '请求头'], ['body', 'POST 参数'],
              ['params', '变量'], ['extract_map', '取字段']];
  box.hidden = false;
  box.innerHTML =
    '<div class="ae-top">' +
      '<div class="ae-title">接口</div>' +
      '<input id="aeName" placeholder="接口名，例如：天气查询" style="width:200px">' +
      '<span class="sp"></span>' +
      '<div class="row" style="gap:8px">' +
        '<button id="aeSave" type="button">保存接口</button>' +
        '<button class="grey sm" id="aeProbe" type="button">用力拉一次，看真实返回</button>' +
        '<button class="grey sm" id="aeClear" type="button">清除预览</button>' +
        '<button class="grey sm" id="aeDone" type="button">关闭</button>' +
      '</div>' +
    '</div>' +
    '<div class="ae-main">' +
      '<div class="ae-req">' +
        '<div class="row" style="gap:8px">' +
          '<select id="aeMethod" style="width:100px">' +
            ['GET', 'POST'].map(function(m){ return '<option' + ((AE.method || 'GET') === m ? ' selected' : '') + '>' + m + '</option>'; }).join('') +
          '</select>' +
          '<input id="aeUrl" placeholder="接口地址，可以用 {{vars.x}} 占位" style="flex:1">' +
        '</div>' +
        '<div class="ae-tabs">' +
          tabs.map(function(t, i){
            return '<button class="ae-tab' + (i === 0 ? ' on' : '') + '" data-aetab="' + t[0] + '" type="button">' + t[1] + '</button>';
          }).join('') +
        '</div>' +
        '<div class="ae-tabbody" id="aeTabBody"></div>' +
        '<details class="advbox" style="margin-top:10px"><summary>高级：超时 / 缓存</summary>' +
          '<div class="row" style="gap:8px;align-items:center;margin-top:8px">' +
            '<span class="hint">超时（秒）</span><input class="ae-num" id="aeTimeout" type="number" style="width:88px">' +
            '<span class="hint">结果缓存（秒，0 不缓存）</span><input class="ae-num" id="aeCache" type="number" style="width:88px">' +
          '</div>' +
        '</details>' +
      '</div>' +
      '<div class="ae-resp">' +
        '<div class="ae-varsbox">' +
          '<div class="phd">拉取时给变量填值<span class="sp"></span><span class="hint" id="aeMsg"></span></div>' +
          '<div class="ae-vars" id="aeVars"></div>' +
        '</div>' +
        '<div class="pbody">' +
          '<div class="pcol"><div class="phd">返回内容</div><div class="pjsonbox" id="pjson"></div></div>' +
          '<div class="pcol"><div class="phd">能取的字段</div><div class="pleaves" id="pleaves"></div></div>' +
        '</div>' +
        '<div id="parr"></div>' +
      '</div>' +
    '</div>';
  $('aeName').value = AE.name || '';
  $('aeUrl').value = AE.url || '';
  $('aeTimeout').value = AE.timeout || '';
  $('aeCache').value = AE.cache_ttl || '';
  var raw = AE.body_raw;
  var p = AE.id ? PROBE[AE.id] : null;

  $('aeName').oninput = function(){ AE.name = this.value; };
  $('aeMethod').onchange = function(){ AE.method = this.value; };
  $('aeUrl').oninput = function(){ AE.url = this.value; };
  $('aeTimeout').oninput = function(){ AE.timeout = this.value === '' ? 4 : this.value; };
  $('aeCache').oninput = function(){ AE.cache_ttl = this.value === '' ? 0 : this.value; };
  $('aeSave').onclick = function(){ saveApiEntity(AE, this); };
  $('aeProbe').onclick = function(){ runProbeDialog(AE, this); };
  $('aeClear').onclick = function(){
    if (AE.id){ delete PROBE[AE.id]; api('/api/apis/' + AE.id + '/sample', {method: 'DELETE'}); }
    AE.sample = null;
    toast('预览已清掉');
    paintProbeDialog();
  };
  $('aeDone').onclick = function(){ closeApiEditor(); };
  box.querySelectorAll('[data-aetab]').forEach(function(b){
    b.onclick = function(){ selectAeTab(b.dataset.aetab); };
  });
  selectAeTab('query');
  renderVarsBox();
  paintProbeDialog();
}

/* 切页签：高亮和内容必须一起换，不能只换内容 */
function selectAeTab(key){
  var box = $('apied');
  if (!box) return;
  box.querySelectorAll('.ae-tab').forEach(function(x){
    if (x.dataset.aetab === key) x.classList.add('on');
    else x.classList.remove('on');
  });
  renderAeTab(key);
}

function closeApiEditor(){
  var box = $('apied');
  box.hidden = true;
  box.innerHTML = '';
  AE = null;
}

/* ---- 拉取时要填的变量：名字自动认出来，值用下拉/输入框填，跟着接口一起存 */

var DICT_ITEMS = {};   /* 字典名 -> [{k,v}]，只取一次 */

function aeVarSpec(a){
  var spec = {};   /* 变量名 -> {dict: 用到的字典名, label: 说明, declared: 接口声明的} */
  /* 一、接口在「变量」页签里自己声明的，最权威：说明和字典都从这来 */
  (a.params || []).forEach(function(p){
    if (!p || !p.name) return;
    spec[p.name] = { dict: String(p.dict || ''), label: String(p.label || ''), declared: true };
  });
  var blob = [String(a.url || ''), JSON.stringify(a.query || {}), JSON.stringify(a.headers || {}),
              JSON.stringify(a.body || {}), String(a.body_raw || '')].join(' ');
  var m;
  /* dict.表名[键]，键写成 vars.city 或直接 city 都认 */
  var reDict = /dict\.([^\[\]{}]{1,40})\[([^\]{}]{0,80})\]/g;
  while ((m = reDict.exec(blob))){
    var inner = m[2].replace(/^vars\./, '').split(/[.\[]/)[0].trim();
    if (!inner) continue;
    if (!spec[inner]) spec[inner] = {};
    if (!spec[inner].dict) spec[inner].dict = m[1].trim();
  }
  var reVar = /vars\.([A-Za-z0-9_\u4e00-\u9fa5]+)/g;
  while ((m = reVar.exec(blob))){
    if (!spec[m[1]]) spec[m[1]] = {};
  }
  return spec;
}

function aeLoadDict(name){
  if (DICT_ITEMS[name]) return Promise.resolve(DICT_ITEMS[name]);
  return api('/api/dicts/' + encodeURIComponent(name)).then(function(j){
    var items = (j && j.items) || [];
    DICT_ITEMS[name] = items;
    return items;
  }).catch(function(){ return []; });
}

function renderVarsBox(){
  var box = $('aeVars');
  if (!box || !AE) return;
  AE.vars = AE.vars || {};
  var spec = aeVarSpec(AE);
  var names = Object.keys(spec);
  if (!names.length){
    box.innerHTML = '<span class="hint">这个接口没用到 {{vars.x}}，不用填。</span>';
    return;
  }
  box.innerHTML = names.map(function(n, i){
    var d = spec[n].dict;
    var lb = spec[n].label;
    var id = 'aevarlist_' + i;
    var tip = lb || (d ? ('这个变量是查「' + d + '」的键') : '模板里的变量');    return '<div class="vrow">' +
      '<span class="vn" title="' + esc(tip) + '">' +
        esc(n) + (lb ? '<i>' + esc(lb) + '</i>' : '') + '</span>' +
      '<input class="vv" data-var="' + esc(n) + '" data-vlist="' + id + '"' + (d ? ' list="' + id + '"' : '') +
        ' value="' + esc(AE.vars[n] || '') + '"' +
        ' placeholder="' + esc(d ? '填个值，也能从下拉挑' : '填个值') + '">' +
      (d ? '<datalist id="' + id + '" data-dict="' + esc(d) + '"></datalist>' : '') +
      '</div>';
  }).join('') + '<span class="hint">这里填的值只在「用力拉一次」时用；流程里真跑的时候用对话里的真实变量。</span>';
  box.querySelectorAll('input[data-var]').forEach(function(inp){
    inp.oninput = function(){ AE.vars[inp.dataset.var] = inp.value; };
  });
  names.forEach(function(n){
    var d = spec[n].dict;
    if (!d) return;
    aeLoadDict(d).then(function(items){
      var inp = box.querySelector('input[data-vlist][data-var="' + n.replace(/"/g, '') + '"]');
      var dl = inp ? document.getElementById(inp.dataset.vlist) : null;
      if (!dl) return;
      dl.innerHTML = items.map(function(it){
        return '<option value="' + esc(it.k) + '">' + esc(String(it.v == null ? '' : it.v)) + '</option>';
      }).join('');
    }).catch(function(){});
  });
}

/* ---- 接口自己声明「我要哪些变量」，节点挂上时只管给值 */

function renderParamsTab(){
  var wrap = $('aeTabBody');
  if (!wrap || !AE) return;
  AE.params = AE.params || [];
  function dictOpts(cur){
    return '<option value="">（不用字典）</option>' + (S.dicts || []).map(function(d){
      return '<option value="' + esc(d.name) + '"' + (cur === d.name ? ' selected' : '') + '>' +
        esc(d.name) + '</option>';
    }).join('');
  }
  function rowHtml(p){
    p = p || {};
    return '<div class="parow" data-prow>' +
      '<input class="pn" data-p="name" value="' + esc(p.name || '') + '" placeholder="变量名，如 city">' +
      '<input data-p="label" value="' + esc(p.label || '') + '" placeholder="说明，如 城市名">' +
      '<select data-p="dict">' + dictOpts(p.dict) + '</select>' +
      '<input data-p="default" value="' + esc(p.default || '') + '" placeholder="试接口时的值">' +
      '<button class="mini" data-pdel type="button">×</button></div>';
  }
  wrap.innerHTML = '<div class="parow parow-h"><span>变量名</span><span>说明</span>' +
      '<span>字典（试接口时从这挑）</span><span>默认值</span><span class="pnc"></span></div>' +
    '<div class="ae-kvlist" id="aeParams">' + AE.params.map(rowHtml).join('') + '</div>' +
    '<button class="grey sm" data-padd type="button">＋ 加一个变量</button>' +
    '<span class="hint">这里声明这个接口需要哪些变量，地址、参数、请求头、POST 体里直接写 {{变量名}}（如 {{city}}）。' +
    '流程里的节点挂上这个接口后，会自动列出这几个变量让你给值，不用记名字。' +
    '选了字典的变量，右边「填值」那里就能从字典里挑，省的记名字。</span>';

  function collect(){
    var arr = [];
    wrap.querySelectorAll('[data-prow]').forEach(function(r){
      var o = {
        name: r.querySelector('[data-p="name"]').value.trim(),
        label: r.querySelector('[data-p="label"]').value.trim(),
        dict: r.querySelector('[data-p="dict"]').value,
        default: r.querySelector('[data-p="default"]').value
      };
      if (o.name) arr.push(o);
    });
    AE.params = arr;
    renderVarsBox();   /* 改了声明的字典，右边填值的候选立刻跟着变 */
  }
  function bindRow(r){
    r.querySelectorAll('input').forEach(function(el){ el.oninput = collect; });
    var ds = r.querySelector('[data-p="dict"]');
    if (ds){
      /* 下拉用 addEventListener：改字典立刻刷新右边填值的候选 */
      ds.addEventListener('change', function(){ collect(); });
      ds.addEventListener('input', function(){ collect(); });
    }
    r.querySelector('[data-pdel]').onclick = function(){ r.remove(); collect(); };
  }
  wrap.querySelectorAll('[data-prow]').forEach(bindRow);
  wrap.querySelector('[data-padd]').onclick = function(){
    var list = $('aeParams');
    list.insertAdjacentHTML('beforeend', rowHtml({}));
    var r = list.lastElementChild;
    bindRow(r);
    r.querySelector('[data-p="name"]').focus();
  };
}

/* 一行一个的键值表格：Apifox 那栏的样子 */
function renderAeTab(key){
  if (key === 'body') return renderBodyTab();
  if (key === 'params') return renderParamsTab();
  var wrap = $('aeTabBody');
  if (!wrap || !AE) return;
  var map = AE[key] || {};
  AE[key] = map;
  var ph = KV_PH[key] || ['名称', '值'];
  function rowsHtml(){
    return Object.keys(map).map(function(k){
      return '<div class="kvrow"><input class="k" value="' + esc(k) + '" placeholder="' + esc(ph[0]) + '">' +
        '<input class="v" value="' + esc(map[k]) + '" placeholder="' + esc(ph[1]) + '">' +
        '<button class="mini" data-aedel type="button">×</button></div>';
    }).join('');
  }
  wrap.innerHTML = '<div class="ae-kvlist">' + rowsHtml() + '</div>' +
    '<button class="grey sm" data-aeadd type="button">＋ 加一行</button>' +
    (key === 'extract_map'
      ? '<span class="hint">这里是这个接口的默认字段；节点里也能自己另配一套，节点配了就以节点为准。</span>'
      : (key === 'body' ? '<span class="hint">POST 时按 JSON 发出去，GET 用不上。</span>' : ''));
  function collect(){
    var out = {};
    wrap.querySelectorAll('.kvrow').forEach(function(r){
      var k = r.querySelector('.k').value.trim();
      if (k) out[k] = r.querySelector('.v').value;
    });
    AE[key] = out;
    if (key === 'extract_map') paintProbeDialog();
  }
  wrap.querySelectorAll('.kvrow').forEach(function(r){
    r.querySelector('.k').oninput = collect;
    r.querySelector('.v').oninput = collect;
    r.querySelector('[data-aedel]').onclick = function(){ r.remove(); collect(); };
  });
  wrap.querySelector('[data-aeadd]').onclick = function(){
    var list = wrap.querySelector('.ae-kvlist');
    list.insertAdjacentHTML('beforeend', aeKvRow('', '', ph));
    var row = list.lastElementChild;
    row.querySelector('.k').oninput = collect;
    row.querySelector('.v').oninput = collect;
    row.querySelector('[data-aedel]').onclick = function(){ row.remove(); collect(); };
    row.querySelector('.k').focus();
  };
}

/* ---- 接口的存 / 删 */

function renderBodyTab(){
  var wrap = $('aeTabBody');
  if (!wrap || !AE) return;
  var isForm = String(AE.body_type || 'json').toLowerCase() === 'form';
  if (AE._bodyMode === undefined || AE._bodyMode === null){
    AE._bodyMode = String(AE.body_raw || '').trim() ? 'raw' : 'kv';
  }
  var mode = AE._bodyMode;
  AE.body = AE.body || {};
  // 从库里读出来时两边可能不一致（引擎认 JSON 原文），这里统一一次
  (function normalize(){
    var txt = String(AE.body_raw || '').trim();
    if (!txt){ 
      if (Object.keys(AE.body).length) AE.body_raw = JSON.stringify(AE.body, null, 2);
      return;
    }
    if (txt.indexOf('{{') >= 0) return;
    try {
      var o = JSON.parse(txt);
      if (o && typeof o === 'object' && !Array.isArray(o)) AE.body = o;
    } catch (e){}
  })();
  function seg(on, attr, val, label){
    return '<button class="ae-seg' + (on ? ' on' : '') + '" ' + attr + '="' + val + '" type="button">' + label + '</button>';
  }
  var bar = '<div class="ae-bodybar">' +
      '<span class="hint">发什么</span>' +
      seg(!isForm, 'data-bodytype', 'json', 'JSON') +
      seg(isForm, 'data-bodytype', 'form', '表单') +
      '<span class="ae-sep"></span>' +
      '<span class="hint">怎么填</span>' +
      seg(mode === 'kv', 'data-bodymode', 'kv', '一行一个') +
      seg(mode === 'raw', 'data-bodymode', 'raw', 'JSON 结构') +
    '</div>';
  var body;
  var ph = KV_PH.body || ['字段名', '值'];
  if (mode === 'raw'){
    body = '<textarea class="ae-json" id="aeJson" placeholder=\'{\n  "a": 1,\n  "b": "{{vars.x}}"\n}\'></textarea>' +
      '<div class="row" style="gap:8px;align-items:center">' +
        '<button class="grey sm" data-jsonfmt type="button">格式化</button>' +
        '<button class="grey sm" data-jsonmin type="button">压成一行</button>' +
        '<button class="grey sm" data-jsonkv type="button">转成一行一个</button>' +
        '<span class="hint" id="aeJsonMsg"></span>' +
      '</div>';
  } else {
    body = '<div class="ae-kvlist">' + Object.keys(AE.body).map(function(k){
        return '<div class="kvrow"><input class="k" value="' + esc(k) + '" placeholder="' + esc(ph[0]) + '">' +
          '<input class="v" value="' + esc(AE.body[k]) + '" placeholder="' + esc(ph[1]) + '">' +
          '<button class="mini" data-aedel type="button">×</button></div>';
      }).join('') + '</div>' +
      '<button class="grey sm" data-aeadd type="button">＋ 加一行</button>';
  }
  var hint = isForm
    ? '<span class="hint">表单提交（application/x-www-form-urlencoded）：a=1&b=2。JSON 结构填一个对象也可以，会按同样的键值对发出去。</span>'
    : '<span class="hint">JSON 提交（application/json）：这里的 {{vars.x}} 会替换成变量值再发。GET 请求用不上这一页。</span>';
  wrap.innerHTML = bar + body + hint;

  wrap.querySelectorAll('[data-bodytype]').forEach(function(b){
    b.onclick = function(){ AE.body_type = b.dataset.bodytype; renderBodyTab(); };
  });
  wrap.querySelectorAll('[data-bodymode]').forEach(function(b){
    b.onclick = function(){
      var want = b.dataset.bodymode;
      if (want === 'raw'){
        // 一行一个填过、JSON 原文还空着 → 自动生成一份，切过去就能看能改
        if (!String(AE.body_raw || '').trim() && Object.keys(AE.body || {}).length){
          AE.body_raw = JSON.stringify(AE.body, null, 2);
        }
      } else if (String(AE.body_raw || '').trim()){
        // JSON 原文 → 拆成一行一个；拆不动就留在原文那页
        var obj = null;
        try { obj = JSON.parse(AE.body_raw); } catch (e){ return toast('JSON 原文有错，先改对再切'); }
        if (!obj || typeof obj !== 'object' || Array.isArray(obj)){
          return toast('JSON 顶层不是对象，转不成一行一个，保持原文');
        }
        AE.body = obj;
        AE.body_raw = JSON.stringify(obj, null, 2);
      }
      AE._bodyMode = want;
      renderBodyTab();
    };
  });

  if (mode === 'raw'){
    var ta = $('aeJson'), msg = $('aeJsonMsg');
    ta.value = AE.body_raw || '';
    function plain(){
      return ta.value.indexOf('{{') < 0;
    }
    function check(){
      var txt = ta.value.trim();
      if (!txt){ if (msg) msg.textContent = ''; return false; }
      if (!plain()){ if (msg) msg.textContent = '含变量占位，按原样发出去（不自动格式化）。'; return false; }
      try { JSON.parse(txt); if (msg) msg.textContent = 'JSON 合法 ✓'; return true; }
      catch (e){ if (msg) msg.textContent = 'JSON 有错：' + e.message; return false; }
    }
    ta.oninput = function(){
      AE.body_raw = ta.value;
      // 能拆成对象就顺手同步给「一行一个」，两边永远说的是同一件事
      var txt = ta.value.trim();
      if (txt && plain()){
        try {
          var o = JSON.parse(txt);
          if (o && typeof o === 'object' && !Array.isArray(o)) AE.body = o;
        } catch (e){}
      }
      check();
    };
    check();
    wrap.querySelector('[data-jsonfmt]').onclick = function(){
      var txt = ta.value.trim();
      if (!txt) return toast('先填点东西');
      if (!plain()) return toast('含 {{变量}} 占位，不自动格式化');
      try {
        ta.value = JSON.stringify(JSON.parse(txt), null, 2);
        AE.body_raw = ta.value;
        toast('格式化好了');
      } catch (e){ toast('JSON 有错：' + e.message); }
    };
    wrap.querySelector('[data-jsonmin]').onclick = function(){
      var txt = ta.value.trim();
      if (!txt || !plain()) return toast('含 {{变量}} 占位，压不了一行');
      try {
        ta.value = JSON.stringify(JSON.parse(txt));
        AE.body_raw = ta.value;
        toast('压成一行了');
      } catch (e){ toast('JSON 有错：' + e.message); }
    };
    wrap.querySelector('[data-jsonkv]').onclick = function(){
      var txt = ta.value.trim();
      if (!txt) return toast('先填点东西');
      var obj = null;
      try { obj = JSON.parse(txt); } catch (e){ return toast('JSON 有错：' + e.message); }
      if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return toast('顶层得是一个对象');
      AE.body = obj;
      AE.body_raw = JSON.stringify(obj, null, 2);
      AE._bodyMode = 'kv';
      renderBodyTab();
      toast('转成一行一个了');
    };
    return;
  }

  function collect(){
    var out = {};
    wrap.querySelectorAll('.kvrow').forEach(function(r){
      var k = r.querySelector('.k').value.trim();
      if (k) out[k] = r.querySelector('.v').value;
    });
    AE.body = out;
    // 同步成 JSON 原文，切到「JSON 结构」不用重新抄一遍
    AE.body_raw = Object.keys(out).length ? JSON.stringify(out, null, 2) : '';
  }
  wrap.querySelectorAll('.kvrow').forEach(function(r){
    r.querySelector('.k').oninput = collect;
    r.querySelector('.v').oninput = collect;
    r.querySelector('[data-aedel]').onclick = function(){ r.remove(); collect(); };
  });
  wrap.querySelector('[data-aeadd]').onclick = function(){
    var list = wrap.querySelector('.ae-kvlist');
    list.insertAdjacentHTML('beforeend', aeKvRow('', '', ph));
    var row = list.lastElementChild;
    row.querySelector('.k').oninput = collect;
    row.querySelector('.v').oninput = collect;
    row.querySelector('[data-aedel]').onclick = function(){ row.remove(); collect(); };
    row.querySelector('.k').focus();
  };
}

function saveApiEntity(a, btn){
  if (!a) return;
  if (!String(a.url || '').trim()) return toast('先填接口地址');
  if (btn){ btn.disabled = true; btn.textContent = '保存中…'; }
  var body = {api: {
    id: a.id || '', name: a.name || '', method: a.method || 'GET', url: a.url || '',
    query: a.query || {}, headers: a.headers || {}, body: a.body || {},
    body_raw: a.body_raw || '', body_type: a.body_type || 'json',
    vars: a.vars || {},
    params: a.params || [],
    timeout: a.timeout || 4, cache_ttl: a.cache_ttl || 0,
    extract_map: a.extract_map || {}
  }};
  return api('/api/apis', {method: 'POST', body: body}).then(function(j){
    if (btn){ btn.disabled = false; btn.textContent = '保存接口'; }
    if (!j.ok){ toast(j.error || '保存失败'); return null; }
    a.id = j.id;
    delete a._new;
    toast('已保存：' + (a.name || a.id));
    api('/api/apis').then(function(r){
      S.apis = (r && r.apis) || [];
      renderApiNavIfAny();
    });
    return a.id;
  }).catch(function(e){
    if (btn){ btn.disabled = false; btn.textContent = '保存接口'; }
    toast(String(e));
    return null;
  });
}

function renderApiNavIfAny(){
  if (S.sel && S.graph && S.graph.nodes[S.sel]) renderDrawer();
}

/* ---- 预览区 */

function paintProbeDialog(){
  var jb = $('pjson'), lb = $('pleaves'), ab = $('parr');
  if (!jb || !AE) return;
  var p = AE.id ? PROBE[AE.id] : null;
  var map = AE.extract_map || {};
  if (!p && AE.sample){
    p = PROBE[AE.id] = {text: AE.sample.text || '', leaves: AE.sample.leaves || [],
                        paths: AE.sample.paths || [], varsRaw: '', at: AE.sample_at};
  }
  if (!p){
    jb.innerHTML = '<div class="hint" style="padding:10px">点上面「用力拉一次」，拉到的返回会一直存在这个接口里，下次进来看还是它。</div>';
    lb.innerHTML = '';
    if (ab) ab.innerHTML = '';
    return;
  }
  var got = {};
  Object.keys(map).forEach(function(k){ if (got[map[k]] === undefined) got[map[k]] = k; });
  var txt = (p.text !== undefined && p.text !== null) ? p.text : JSON.stringify(p.data, null, 2);
  jb.innerHTML = '<pre class="probejson">' + esc(String(txt).slice(0, 8000)) + '</pre>';
  var rows = (p.leaves || []).map(function(l){
    var name = got[l.path], on = name !== undefined;
    return '<div class="leafrow' + (on ? ' on' : '') + '">' +
      '<button class="mini" type="button" data-leaf="' + esc(l.path) + '">' + (on ? '－' : '＋') + '</button>' +
      '<code>' + esc(l.path) + '</code><span class="hint">' + esc(l.value) + '</span>' +
      (on ? '<span class="tag on">' + esc(name) + '</span>' : '') + '</div>';
  }).join('');
  lb.innerHTML = rows || '<div class="hint">没识别出能取的字段。</div>';
  lb.querySelectorAll('[data-leaf]').forEach(function(b){
    b.addEventListener('click', function(){
      toggleLeaf(b.dataset.leaf);
      paintProbeDialog();
    });
  });
  if (!ab) return;
  var arrs = (p.paths || []).filter(function(x){ return (x.count || 0) > 0; });
  if (!arrs.length){ ab.innerHTML = ''; return; }
  ab.innerHTML = '<div class="arrbox"><div class="phd">这里是数组：要用「列表」节点一条条循环</div>' +
    arrs.map(function(x){
      var tpl = '{index}. ' + (x.fields || []).slice(0, 3).map(function(f){ return '{data.' + f + '}'; }).join(' / ');
      return '<div class="arrrow"><code>' + esc(x.path) + '</code>' +
        '<span class="hint">' + (x.count || 0) + ' 条 · ' + esc((x.fields || []).join('、')) + '</span>' +
        '<code class="tpl">' + esc(tpl) + '</code></div>';
    }).join('') +
    '<div class="hint">把上面这条路径填进「列表」节点的「列表在返回里的路径」，每条模板照后一段抄。</div></div>';
}

function toggleLeaf(path){
  if (!AE) return;
  var map = AE.extract_map = AE.extract_map || {};
  var cur = null;
  Object.keys(map).forEach(function(k){ if (cur === null && map[k] === path) cur = k; });
  if (cur !== null){
    delete map[cur];
    toast('已移除：' + cur);
  } else {
    var segs = path.split('.').filter(function(s){ return s && !/^\d+$/.test(s); });
    var name = segs[segs.length - 1] || 'value';
    while (map[name] !== undefined) name = name + '_2';
    map[name] = path;
    toast('已加：' + name + ' ← ' + path);
  }
  selectAeTab('extract_map');
}

/* ---- 拉一次 */

function runProbeDialog(a, btn){
  if (!a) return;
  var msg = $('aeMsg');
  var vars = {};
  Object.keys(a.vars || {}).forEach(function(k){
    var v = String(a.vars[k] == null ? '' : a.vars[k]).trim();
    if (v) vars[k] = v;
  });
  if (!String(a.url || '').trim()) return toast('先填接口地址');
  if (btn){ btn.disabled = true; }
  if (msg) msg.textContent = '正在请求…';
  api('/api/fetch-sample', {method: 'POST', body: {
    api_id: a.id || '', url: a.url, method: a.method || 'GET',
    query: a.query || {}, headers: a.headers || {},
    body: a.body || {}, body_raw: a.body_raw || '', body_type: a.body_type || 'json',
    timeout: a.timeout || 4, vars: vars
  }}).then(function(j){
    if (btn) btn.disabled = false;
    if (!j.ok){
      if (msg) msg.textContent = (j.error || '请求失败') + '。';
      return;
    }
    var text = JSON.stringify(j.data, null, 2);
    var sample = {text: text, leaves: j.leaves || [], paths: j.paths || [], vars: vars};
    if (a.id){
      PROBE[a.id] = {text: text, leaves: sample.leaves, paths: sample.paths};
      a.sample = {text: text, leaves: sample.leaves, paths: sample.paths, vars: vars};
    }
    if (msg) msg.textContent = '拉到了，' + sample.leaves.length + ' 个字段可挑。';
    paintProbeDialog();
    selectAeTab('extract_map');
    saveApiEntity(a).then(function(id){
      if (!id) { if (msg) msg.textContent = '拉到了，但没存下来（先保存接口）。'; return; }
      api('/api/apis/' + id + '/sample', {method: 'POST', body: sample}).then(function(){
        if (msg) msg.textContent = '拉到了，' + sample.leaves.length + ' 个字段可挑，已存进接口。';
        api('/api/apis').then(function(r){ S.apis = (r && r.apis) || []; });
      });
    });
  }).catch(function(e){
    if (btn) btn.disabled = false;
    if (msg) msg.textContent = String(e);
  });
}

function outputsHtml(n, id){
  var schema = S.schemas[n.type] || {};
  if (n.type === 'end' || n.type === 'condition') return '';
  var h = '<div class="fld"><label>成功后去哪</label>' + nodeSelect('cfg:next', (n.outputs || {}).next) + '</div>';
  if (n.type === 'http' || n.type === 'list' || n.type === 'ask'){
    h += '<div class="fld"><label>失败后去哪（可选）</label>' + nodeSelect('cfg:on_error', (n.outputs || {}).on_error) + '</div>';
  }
  return h;
}

function bindForm(id){
  var n = S.graph.nodes[id];
  var box = $('drawer');
  box.querySelectorAll('[data-cfg]').forEach(function(el){
    el.addEventListener('input', function(){
      var key = el.dataset.cfg, val = el.value;
      if (key === 'title'){ n.title = val; renderCanvas(); return; }
      if (val === '' && el.type !== 'checkbox'){
        if (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT' || el.tagName === 'SELECT') delete n.config[key];
      } else {
        n.config[key] = el.type === 'checkbox' ? el.checked : (el.type === 'number' ? val : val);
      }
      if (el.type === 'checkbox' && key === 'clear_vars') n.config.clear_vars = el.checked;
      renderCanvas();
      drawEdges();
    });
  });
  box.querySelectorAll('.cfg\\:next, .cfg\\:default_next, .cfg\\:on_error').forEach(function(el){
    el.addEventListener('change', function(){
      var key = el.className.replace('cfg:', '');
      if (key === 'next' || key === 'on_error'){
        n.outputs[key] = el.value || '';
      } else {
        n.config[key] = el.value || '';
      }
      renderCanvas();
    });
  });
  box.querySelectorAll('.varbtn').forEach(function(b){
    b.addEventListener('click', function(){
      var menu = b.parentNode.querySelector('.chips');
      if (menu) menu.hidden = !menu.hidden;
    });
  });
  box.querySelectorAll('[data-chip]').forEach(function(b){
    b.addEventListener('click', function(){
      var fld = b.closest('.fld');
      var target = box._lastFocus;
      if (!target || !box.contains(target)){
        target = fld && (fld.querySelector('input[data-cfg], textarea[data-cfg]') || fld.querySelector('textarea, input'));
      }
      if (!target) target = box.querySelector('textarea:focus') || box.querySelector('textarea');
      if (!target) return toast('先点一下要填的输入框');
      var pos = target.selectionStart === undefined ? target.value.length : target.selectionStart;
      target.value = target.value.slice(0, pos) + b.dataset.chip + target.value.slice(pos);
      target.dispatchEvent(new Event('input', {bubbles:true}));
      target.focus();
      var menu = b.closest('.chips');
      if (menu) menu.hidden = true;
    });
  });
  box.querySelectorAll('input, textarea').forEach(function(el){
    el.addEventListener('focus', function(){ box._lastFocus = el; });
  });
  box.querySelectorAll('[data-pvals]').forEach(function(wrap){
    wrap.addEventListener('input', function(){
      var out = {};
      wrap.querySelectorAll('[data-pval]').forEach(function(el){
        var k = el.dataset.pval;
        if (k && el.value !== '') out[k] = el.value;
      });
      n.config.param_values = out;
      renderCanvas();
    });
  });
  box.querySelectorAll('[data-kv]').forEach(function(wrap){
    var key = wrap.dataset.kv;
    wrap.addEventListener('input', function(){
      var map = {};
      wrap.querySelectorAll('.kvrow').forEach(function(row){
        var k = row.querySelector('.k').value.trim();
        if (k) map[k] = row.querySelector('.v').value;
      });
      n.config[key] = map;
    });
  });
  box.querySelectorAll('[data-items]').forEach(function(wrap){
    wrap.addEventListener('input', function(){ collectItems(wrap, n); renderCanvas(); });
    wrap.addEventListener('change', function(){ collectItems(wrap, n); renderCanvas(); });
  });
  box.querySelectorAll('[data-rules]').forEach(function(wrap){
    wrap.addEventListener('input', function(){ collectRules(wrap, n); drawEdges(); });
    wrap.addEventListener('change', function(){ collectRules(wrap, n); drawEdges(); });
  });
  box.querySelectorAll('[data-act]').forEach(function(b){
    b.addEventListener('click', function(){
      var act = b.dataset.act;
      if (act === 'delNode'){
        askDialog('删除节点', '<p>删掉这个节点？指向它的连线会一起清掉。</p>', function(){
          deleteNode(id);
        }, '删除');
      } else if (act === 'setStart'){
        S.graph.start_node = id;
        renderEditor();
        toast('已设为入口');
      } else if (act === 'addKv'){
        var kv = box.querySelector('[data-kv]');
        kv.insertAdjacentHTML('beforeend', kvRow('', ''));
      } else if (act === 'addItem'){
        var items = box.querySelector('[data-items]');
        items.insertAdjacentHTML('beforeend', itemRow({key: String(items.querySelectorAll('.itemrow').length + 1)}));
      } else if (act === 'addRule'){
        var rulesEl = box.querySelector('[data-rules]');
        rulesEl.insertAdjacentHTML('beforeend', ruleRow({field:'{{vars.x}}', op:'=='}));
      } else if (act === 'apiopen'){
        var apiId = (S.graph.nodes[id].config || {}).api_id;
        if (!apiId) return toast('先在上面「用哪个接口」里挑一个');
        api('/api/apis/' + apiId).then(function(r){
          if (!r.ok) return toast(r.error || '读不出来');
          var a = r.api;
          if (a.sample) PROBE[a.id] = {text: a.sample.text || '', leaves: a.sample.leaves || [],
                                       paths: a.sample.paths || [], varsRaw: ''};
          openApiEditor(a);
        });
      } else if (act === 'delRow'){
        delRowAct(id, b);
      }
    });
  });
}

function delRowAct(id, b){
  var n = S.graph.nodes[id];
  var box = $('drawer');
  b.parentNode.remove();
  var w1 = box.querySelector('[data-kv]'), w2 = box.querySelector('[data-items]'), w3 = box.querySelector('[data-rules]');
  if (w1) applyKv(w1, n);
  if (w2) collectItems(w2, n);
  if (w3) collectRules(w3, n);
  renderCanvas();
}

function applyKv(wrap, n){
  var key = wrap.dataset.kv, map = {};
  wrap.querySelectorAll('.kvrow').forEach(function(row){
    var k = row.querySelector('.k').value.trim();
    if (k) map[k] = row.querySelector('.v').value;
  });
  n.config[key] = map;
}

function collectItems(wrap, n){
  var out = [];
  wrap.querySelectorAll('.itemrow').forEach(function(row, i){
    var it = {
      key: row.querySelector('.k').value.trim() || String(i + 1),
      label: row.querySelector('.l').value,
      next: row.querySelector('select').value || ''
    };
    out.push(it);
  });
  n.config.items = out;
}

function collectRules(wrap, n){
  var out = [];
  wrap.querySelectorAll('.rulerow').forEach(function(row){
    out.push({
      field: row.querySelector('.f').value.trim(),
      op: row.querySelector('.o').value,
      value: row.querySelector('.v').value,
      target: row.querySelector('select').value || ''
    });
  });
  n.config.rules = out;
}

function deleteNode(id){
  var g = S.graph;
  delete g.nodes[id];
  Object.keys(g.nodes).forEach(function(nid){
    var n = g.nodes[nid];
    Object.keys(n.outputs || {}).forEach(function(k){ if (n.outputs[k] === id) n.outputs[k] = ''; });
    if (n.type === 'menu') (n.config.items || []).forEach(function(it){ if (it.next === id) it.next = ''; });
    if (n.type === 'condition'){
      (n.config.rules || []).forEach(function(r){ if (r.target === id) r.target = ''; });
      if (n.config.default_next === id) n.config.default_next = '';
    }
  });
  if (g.start_node === id) g.start_node = Object.keys(g.nodes)[0] || '';
  S.sel = null;
  renderEditor();
}

/* ---------- 调试抽屉 ---------- */

function renderDebug(box){
  var bubbles = S.debug.map(function(m){
    return '<div class="bub ' + (m.dir === 'in' ? 'in' : 'out') + '">' + esc(m.text) + '</div>' +
      (m.traces && m.traces.length ? traceHtml(m.traces) : '');
  }).join('');
  box.innerHTML =
    '<div class="bubbles" id="bubbles">' + (bubbles || '<div class="hint">用固定调试会话 <code>debug:local</code> 试跑，和真实用户完全隔离。</div>') + '</div>' +
    '<div style="padding:10px 12px;border-top:1px solid var(--line)">' +
      '<div class="row"><input id="dbgInput" placeholder="发一句，比如：菜单 / 1 / 2" style="flex:1">' +
      '<button id="dbgSend">发送</button></div>' +
      '<div class="row" style="margin-top:8px"><button class="grey sm" id="dbgReset">重置会话</button>' +
      '<span class="hint" id="dbgState"></span></div>' +
    '</div>';
  var list = $('bubbles');
  if (list) list.scrollTop = list.scrollHeight;
  $('dbgSend').onclick = sendDebug;
  $('dbgInput').onkeydown = function(e){ if (e.key === 'Enter') sendDebug(); };
  $('dbgReset').onclick = function(){
    api('/api/debug/reset', {method:'POST', body:{}}).then(function(){ S.debug = []; renderDebug(box); toast('会话已重置'); });
  };
}

function traceHtml(traces){
  return '<div class="trace">' + traces.map(function(t){
    var badge = t.status === 'error' ? '<span class="tag err">错误</span>' :
      (t.status === 'wait' ? '<span class="tag warn">等待</span>' : '<span class="tag on">ok</span>');
    return '<div class="t-row">' + badge + '<span class="nm">' + esc(t.node_type) + '</span>' +
      '<span class="hint">' + esc(t.node_id) + '</span>' +
      '<span class="ms">' + (t.cost_ms || 0) + ' ms</span></div>' +
      (t.error ? '<pre>' + esc(t.error) + '</pre>' : '') +
      (t.note ? '<pre>' + esc(t.note) + '</pre>' : '');
  }).join('') + '</div>';
}

function sendDebug(){
  var el = $('dbgInput');
  var text = (el.value || '').trim();
  if (!text) return;
  el.value = '';
  S.debug.push({dir:'in', text: text});
  var box = $('drawer');
  renderDebug(box);
  api('/api/debug/send', {method:'POST', body:{text: text}}).then(function(j){
    if (!j.ok){
      S.debug.push({dir:'out', text: j.error || '发送失败'});
    } else {
      S.debug.push({dir:'out', text: j.reply || '(本轮没有回复)', traces: j.traces});
      var st = $('dbgState');
      if (st) st.textContent = '停留节点：' + (j.node_id || '—') + '｜状态：' + (j.status || '');
    }
    renderDebug(box);
  });
}

/* ---------------------------------------------------------------- 数据字典 */

var DICT = {list: [], name: '', items: []};

function dictsPage(){
  $('app').innerHTML = '<div class="wrap" id="page"></div>';
  loadDicts();
}

function loadDicts(select){
  api('/api/dicts').then(function(j){
    if (!j.ok) return toast(j.error || '加载失败');
    DICT.list = j.dicts || [];
    if (select) DICT.name = select;
    var has = DICT.list.some(function(d){ return d.name === DICT.name; });
    if (!has) DICT.name = DICT.list.length ? DICT.list[0].name : '';
    renderDicts();
  });
}

function renderDicts(){
  var left = DICT.list.map(function(d){
    return '<div class="dictitem' + (d.name === DICT.name ? ' on' : '') + '" data-dict="' + esc(d.name) + '">' +
      '<b>' + esc(d.name) + '</b><span class="hint">' + d.n + ' 条</span></div>';
  }).join('');
  var main = DICT.name ? dictEditorHtml() :
    '<div class="empty"><h3>还没有字典</h3><p>点右上「＋ 新建字典」，比如建一张「城市」，填上 <b>杭州</b> → <b>latitude=40.09&amp;longitude=113.29</b>，流程里就能直接用了。</p></div>';
  $('page').innerHTML =
    '<div class="card"><div class="card-t"><h3>数据字典</h3><span class="sp"></span>' +
      '<button id="newDict">＋ 新建字典</button></div>' +
      '<div class="desc">这里放你自己的对照表：「城市 → 接口参数」「地区 → 地区编码」「书名 → ISBN」都行。' +
      '引擎只会按「表名 + 键」查值，不懂表里装的是什么；表存在运行库里，不跟着代码走。</div>' +
      '<div class="dictwrap"><div class="dictlist">' +
        (left || '<div class="hint" style="padding:10px">还没有字典</div>') + '</div>' +
        '<div class="dictmain">' + main + '</div></div></div>';
  bindDicts();
  if (DICT.name) loadDictItems(DICT.name);
}

function dictEditorHtml(){
  var name = DICT.name;
  return '<div class="dicthead"><div>' +
      '<h4 style="margin:0 0 2px">' + esc(name) + '</h4>' +
      '<span class="hint">流程里这样引用：<code>{{dict.' + esc(name) + '[vars.变量名]}}</code></span>' +
    '</div><span class="sp"></span>' +
    '<button class="grey sm" id="dictCopy" type="button">复制写法</button>' +
    '<button class="grey sm" id="dictPaste" type="button">批量粘贴</button>' +
    '<button class="grey sm" id="dictAddRow" type="button">＋ 加一行</button>' +
    '<button class="danger sm" id="dictDel" type="button">删掉这张表</button>' +
    '<button id="dictSave" type="button">保存</button></div>' +
    '<div class="hint" style="margin:6px 0 10px">左边填用户可能发的内容，右边填接口要的参数。用户发「杭州市」「浙江杭州」也能对上「杭州」。</div>' +
    '<div id="dictRows" class="dictrows"><div class="hint">加载中…</div></div>';
}

function dictRowHtml(k, v){
  return '<div class="dictrow"><input class="k" value="' + esc(k || '') + '" placeholder="用户会发的，比如 杭州">' +
    '<span class="arrow">→</span>' +
    '<input class="v" value="' + esc(v || '') + '" placeholder="接口要的，比如 latitude=40.09&longitude=113.29">' +
    '<button class="mini" data-act="delDictRow" type="button">×</button></div>';
}

function loadDictItems(name){
  api('/api/dicts/' + encodeURIComponent(name)).then(function(j){
    var box = $('dictRows');
    if (!box) return;
    if (!j.ok) { box.innerHTML = '<div class="hint">' + esc(j.error || '加载失败') + '</div>'; return; }
    DICT.items = j.items || [];
    var rows = DICT.items.map(function(it){ return dictRowHtml(it.k, it.v); }).join('');
    box.innerHTML = rows + (DICT.items.length ? '' : dictRowHtml('', ''));
  });
}

function bindDicts(){
  if ($('newDict')) $('newDict').onclick = function(){
    askDialog('新建字典',
      '<div class="fld"><label>表名</label><input id="ndName" placeholder="例如：城市"></div>' +
      '<div class="fld"><label>备注（可选）</label><input id="ndNote" placeholder="例如：城市名 → 天气接口参数"></div>',
      function(){
        var name = ($('ndName').value || '').trim();
        if (!name) return toast('起个名字');
        api('/api/dicts', {method:'POST', body:{name: name, note: ($('ndNote').value || '').trim()}}).then(function(j){
          if (!j.ok) return toast(j.error || '失败');
          toast('已新建'); loadDicts(name);
        });
      }, '创建');
    setTimeout(function(){ var el = $('ndName'); if (el) el.focus(); }, 60);
  };

  var list = document.querySelector('.dictlist');
  if (list) list.addEventListener('click', function(e){
    var it = e.target.closest('[data-dict]');
    if (!it) return;
    DICT.name = it.dataset.dict;
    renderDicts();
  });

  var main = document.querySelector('.dictmain');
  if (main) main.addEventListener('click', function(e){
    var b = e.target.closest('[data-act="delDictRow"]');
    if (b) return b.parentNode.remove();
  });

  if ($('dictAddRow')) $('dictAddRow').onclick = function(){
    var wrap = $('dictRows');
    var div = document.createElement('div');
    div.innerHTML = dictRowHtml('', '');
    wrap.appendChild(div.firstChild);
    var inputs = wrap.querySelectorAll('.dictrow .k');
    if (inputs.length) inputs[inputs.length - 1].focus();
  };

  if ($('dictCopy')) $('dictCopy').onclick = function(){
    var text = '{{dict.' + DICT.name + '[vars.city]}}';
    if (navigator.clipboard) navigator.clipboard.writeText(text).then(function(){ toast('已复制：' + text); });
    else toast(text);
  };

  if ($('dictPaste')) $('dictPaste').onclick = function(){
    askDialog('批量粘贴',
      '<div class="hint">一行一条，用 <b>=</b> 或 <b>Tab</b> 隔开。例如：<br>杭州=latitude=40.09&amp;longitude=113.29</div>' +
      '<div class="fld"><textarea id="dpText" rows="8" style="font-family:ui-monospace,Consolas,monospace"></textarea></div>',
      function(){
        var text = ($('dpText').value || '');
        var added = 0;
        text.split(/\r?\n/).forEach(function(line){
          line = line.trim();
          if (!line) return;
          var m = line.split(/\t|=|\s{2,}/);
          var k = (m[0] || '').trim();
          var v = line.slice(k.length).replace(/^[\t=]/, '').trim();
          if (!k) return;
          var wrap = $('dictRows');
          var div = document.createElement('div');
          div.innerHTML = dictRowHtml(k, v);
          wrap.appendChild(div.firstChild);
          added++;
        });
        toast(added ? '已贴入 ' + added + ' 条，记得点保存' : '没读到内容');
      }, '贴进来');
  };

  if ($('dictDel')) $('dictDel').onclick = function(){
    askDialog('删掉这张表', '<p>「' + esc(DICT.name) + '」整张表都会删掉，用到它的流程会查不到值。</p>', function(){
      api('/api/dicts/' + encodeURIComponent(DICT.name), {method:'DELETE'}).then(function(j){
        if (!j.ok) return toast(j.error || '失败');
        toast('已删除'); DICT.name = ''; loadDicts();
      });
    }, '删除');
  };

  if ($('dictSave')) $('dictSave').onclick = function(){
    var items = [];
    document.querySelectorAll('#dictRows .dictrow').forEach(function(r){
      var k = r.querySelector('.k').value.trim();
      var v = r.querySelector('.v').value.trim();
      if (k) items.push({k: k, v: v});
    });
    api('/api/dicts/' + encodeURIComponent(DICT.name), {method:'PUT', body:{items: items, replace: true}}).then(function(j){
      if (!j.ok) return toast(j.error || '保存失败');
      toast('已保存 ' + (j.count || 0) + ' 条');
      loadDicts(DICT.name);
    });
  };
}

/* ---------------------------------------------------------------- 记录与轨迹 */

function logsPage(){
  $('app').innerHTML = '<div class="wrap"><div class="card">' +
    '<div class="card-t"><h3>记录与轨迹</h3><span class="sp"></span>' +
      '<input id="fUser" placeholder="按用户标识过滤" style="width:200px">' +
      '<label class="row" style="gap:6px"><input type="checkbox" id="fErr" style="width:auto"><span class="hint">只看有异常</span></label>' +
      '<button id="fGo" class="grey">查询</button></div>' +
    '<div class="logs"><div class="panel"><div class="panel-h">用户<span class="hint" id="sCount"></span></div>' +
      '<div class="panel-b list" id="sList"></div></div>' +
      '<div class="panel detail"><div class="detail-h" id="dHead">从左边选一个用户看对话与每一步的执行轨迹</div>' +
      '<div id="dBody" style="overflow:auto;flex:1"></div></div></div></div>';
  $('fGo').onclick = function(){ loadSessions(); };
  $('fUser').onkeydown = function(e){ if (e.key === 'Enter') loadSessions(); };
  $('fErr').onchange = function(){ loadSessions(); };
  loadSessions();
}

function loadSessions(){
  var q = [];
  var u = ($('fUser') || {}).value;
  if (u) q.push('user_id=' + encodeURIComponent(u));
  if ($('fErr') && $('fErr').checked) q.push('has_error=1');
  api('/api/logs/sessions' + (q.length ? '?' + q.join('&') : '')).then(function(j){
    S.logSessions = j.sessions || [];
    $('sCount').textContent = '　' + S.logSessions.length + ' 个';
    $('sList').innerHTML = S.logSessions.length ? S.logSessions.map(function(s){
      var badge = s.state === 'waiting' ? '<span class="tag warn">等待中</span>' :
        (s.has_error ? '<span class="tag err">有异常</span>' : '<span class="tag off">空闲</span>');
      return '<div class="item" data-uid="' + esc(s.user_id) + '">' +
        '<b>' + esc(s.user_id) + '</b> ' + badge +
        '<div class="meta"><span>' + esc(s.last_at) + '</span><span>' + s.msg_count + ' 条</span>' +
        (s.flow_name ? '<span>' + esc(s.flow_name) + '</span>' : '') + '</div></div>';
    }).join('') : '<div class="empty"><p>还没有对话记录。</p></div>';
    $('sList').querySelectorAll('.item').forEach(function(el){
      el.onclick = function(){
        $('sList').querySelectorAll('.item').forEach(function(x){ x.classList.remove('on'); });
        el.classList.add('on');
        loadDetail(el.dataset.uid);
      };
    });
    if (S.logSessions.length && !S.logSel) loadDetail(S.logSessions[0].user_id);
  });
}

function loadDetail(uid){
  S.logSel = uid;
  api('/api/logs/sessions/' + encodeURIComponent(uid)).then(function(j){
    var logs = j.logs || [];
    $('dHead').innerHTML = '<b>' + esc(uid) + '</b><span class="hint">' + logs.length + ' 条消息</span>' +
      '<span style="flex:1"></span><button class="grey sm" id="forceReset">强制重置该用户会话</button>';
    $('forceReset').onclick = function(){
      askDialog('重置会话', '<p>清掉这个用户的当前会话状态，他下次发消息会从头开始。</p>', function(){
        api('/api/logs/sessions/' + encodeURIComponent(uid) + '/reset', {method:'POST'}).then(function(r){
          if (!r.ok) return toast(r.error || '失败');
          toast('已重置'); loadSessions();
        });
      }, '重置');
    };
    $('dBody').innerHTML = logs.length ? logs.map(function(lg){
      var traces = (lg.traces || []).map(function(t){
        var badge = t.status === 'error' ? '<span class="tag err">错误</span>' :
          (t.status === 'wait' ? '<span class="tag warn">等待</span>' : '<span class="tag on">ok</span>');
        var warn = (t.cost_ms || 0) > 3000 ? ' style="color:#e08a00"' : '';
        return '<div class="t-row">' + badge + '<span class="nm">' + esc(t.node_type) + '</span>' +
          '<span class="hint">' + esc(t.node_id) + '</span>' +
          '<span class="ms"' + warn + '>' + (t.cost_ms || 0) + ' ms</span></div>' +
          (t.error_msg ? '<pre style="color:#d64545">' + esc(t.error_msg) + '</pre>' : '') +
          (t.vars_snapshot && t.vars_snapshot !== '{}' ? '<pre>' + esc(t.vars_snapshot) + '</pre>' : '');
      }).join('');
      return '<div class="logline"><div class="who">' +
        (lg.direction === 'in' ? '用户' : '机器人') + ' · ' + esc(lg.created_at) +
        (lg.is_debug ? ' · 调试' : '') + '</div>' +
        '<div class="txt">' + esc(lg.content) + '</div>' +
        (traces ? '<details class="trace" style="margin-top:8px"><summary class="hint" style="cursor:pointer">查看执行轨迹（' + (lg.traces || []).length + ' 步）</summary>' + traces + '</details>' : '') +
        '</div>';
    }).join('') : '<div class="empty"><p>这个用户还没有记录。</p></div>';
  });
}

/* ---------------------------------------------------------------- 启动 */

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
else boot();
window.addEventListener('hashchange', function(){ if (S.me && S.me.logged_in) route(); });
