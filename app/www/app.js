const $ = id => document.getElementById(id)
const form = $('rules'), modal = document.querySelector('dialog'), content = $('content')
const icons = {
  external:'M14 3h7v7M21 3L11 13M10 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-5',
  folder:'M2 7V5a2 2 0 0 1 2-2h5l3 3h8a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V7zm0 2h20',
  file:'M5 2h9l5 5v15H5z M14 2v6h5M9 13h6M9 17h4',
  sort:'M6 9l6-6 6 6M6 15l6 6 6-6', up:'M6 15l6-6 6 6',
  down:'M6 9l6 6 6-6', arrow:'M4 12h16m-6-6 6 6-6 6',
  refresh:'M21 9a9 9 0 0 0-15.36-3.36L3 9m0-6v6h6M3 15a9 9 0 0 0 15.36 3.36L21 15m0 6v-6h-6',
  history:'M3 12a9 9 0 1 1 2.64 6.36M3 5v7h7M12 7v5l3 2',
  undo:'M9 5l-6 6 6 6M4 11h10q7 0 7 8'
}
function icon(name) {
  const i = document.createElement('i')
  i.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="'+icons[name]+'"/></svg>'
  return i
}
document.querySelectorAll('[data-icon]').forEach(i => i.replaceWith(icon(i.dataset.icon)))
function add(parent, tag, text = '') {
  const node = document.createElement(tag)
  node.textContent = text
  parent.append(node)
  return node
}
async function api(action, data = {}, signal) {
  const res = await fetch('api/' + action, {
    method:'POST', headers:{'Content-Type':'application/json','X-BatchRename':'1'},
    body:JSON.stringify(data), signal
  })
  const result = await res.json()
  if (!res.ok) throw Error(result.error)
  return result
}
let path = '', format = '', changed = false, busy = false, last, snapshot
let version = 0, timer, toastTimer, excluded = new Set(), rows = []
function warn(message = '') {
  $('warning').hidden = !message
  $('warning').textContent = message
}
function toast(message) {
  $('toast').hidden = false
  $('toast').textContent = message
  clearTimeout(toastTimer)
  toastTimer = setTimeout(() => $('toast').hidden = true, 3500)
}
function setLoading(button, loading) {
  if (!button) return
  button.disabled = loading
  button.setAttribute('aria-busy', String(loading))
}
function options() {
  const f = form.elements
  return {search:f.search.value, replace:f.replace.value, regex:f.regex.checked,
    sensitive:f.sensitive.checked, first:!f.all.checked, scope:f.scope.value,
    type:f.type.value, recursive:f.recursive.checked, number:f.number.checked,
    case:format, excluded:[...excluded]}
}
function visible() { return rows.filter(r => !changed || r.new !== r.name) }
const nameOrder = new Intl.Collator('zh-CN', {numeric:true, sensitivity:'base'})
const sortModes = [
  {direction:0, order:'none', icon:'sort', next:'按原名称升序排列'},
  {direction:1, order:'ascending', icon:'up', next:'按原名称降序排列'},
  {direction:-1, order:'descending', icon:'down', next:'恢复默认顺序'}
]
let sortIndex = 0
$('sortName').onclick = () => {
  sortIndex = (sortIndex + 1) % sortModes.length
  const button = $('sortName'), mode = sortModes[sortIndex]
  button.parentElement.setAttribute('aria-sort',mode.order)
  button.replaceChildren(icon(mode.icon))
  button.title = mode.next
  button.setAttribute('aria-label',mode.next)
  render()
  document.querySelector('.scroll').scrollTop = 0
}
function render() {
  const list = visible(), active = rows.filter(r => r.active)
  const {direction} = sortModes[sortIndex]
  if (direction) list.sort((a,b) => direction * nameOrder.compare(a.name,b.name))
  const errors = active.filter(r => r.error)
  const selected = list.filter(r => r.selected).length
  $('select').checked = selected > 0 && selected === list.length
  $('select').indeterminate = selected > 0 && selected < list.length
  $('select').disabled = !list.length
  $('total').textContent = rows.length
  $('stats').textContent = '已选择 ' + rows.filter(r => r.selected).length + ' 项 · 将重命名 ' + active.length + ' 项'
  $('apply').disabled = busy || !snapshot || !!errors.length || !active.length
  $('undo').hidden = !last
  $('empty').hidden = !!list.length
  $('empty').querySelector('h2').textContent = !path ? '选择要重命名的目录' : rows.length ? '暂无名称变化' : '没有可显示的项目'
  $('empty').querySelector('p').textContent = path ? '请检查目录、筛选范围或搜索规则' : '选择后即可在这里预览名称变化'
  $('open').hidden = !!path
  if (errors.length) warn(errors.length + ' 项无法重命名，请调整规则或取消勾选标红项。')
  const body = document.querySelector('tbody')
  const fragment = document.createDocumentFragment()
  for (const row of list) {
    const tr = add(fragment,'tr')
    tr.className = row.error ? 'bad' : row.active ? '' : 'dim'
    const box = add(add(tr,'td'),'input')
    box.type = 'checkbox'
    box.setAttribute('aria-label', row.path)
    box.checked = row.selected
    box.onchange = () => selectRows([row],box.checked)
    const before = add(tr,'td')
    before.className = row.folder ? 'folder' : ''
    before.append(icon(row.folder ? 'folder' : 'file'),row.name)
    const parent = row.path.slice(path.length+1,-row.name.length)
    if (parent) add(before,'small',parent)
    const arrow = add(tr,'td')
    if (row.active) arrow.append(icon('arrow'))
    const after = add(tr,'td',row.active ? row.new : '—')
    if (row.error) add(after,'small',row.error)
  }
  body.replaceChildren(fragment)
}
function selectRows(list, checked) {
  list.forEach(r => checked ? excluded.delete(r.path) : excluded.add(r.path))
  refresh(0)
}
// The server handles one request at a time. Keep only the latest pending preview.
let previewRunning = false, pendingPreview, previewController
async function runPreview(current) {
  if (current !== version || busy || !path) return
  if (previewRunning) {
    pendingPreview = current
    return
  }
  previewRunning = true
  previewController = new AbortController()
  try {
    const request = {path,options:options()}
    const result = await api('preview', request, previewController.signal)
    if (current !== version) return
    snapshot = {...request,digest:result.digest}
    rows = result.rows
    warn()
    render()
  } catch(e) {
    if (current !== version) return
    rows = []
    render()
    warn(e.message)
  } finally {
    previewRunning = false
    previewController = null
    if (pendingPreview) {
      const next = pendingPreview
      pendingPreview = null
      runPreview(next)
    }
  }
}
function refresh(delay = rows.length >= 2000 ? 350 : 180) {
  const current = ++version
  clearTimeout(timer)
  pendingPreview = null
  snapshot = null
  $('apply').disabled = true
  $('hint').hidden = !form.elements.regex.checked
  document.querySelectorAll('[data-case]').forEach(b => b.setAttribute('aria-pressed',b.dataset.case === format))
  if (!path || busy) return
  $('stats').textContent = '正在预览…'
  timer = setTimeout(() => runPreview(current), delay)
}
form.oninput = () => refresh()
form.onsubmit = e => e.preventDefault()
document.querySelectorAll('[data-case]').forEach(b => b.onclick = () => {
  format = format === b.dataset.case ? '' : b.dataset.case
  refresh()
})
$('reset').onclick = () => {form.reset(); format = ''; excluded.clear(); refresh(0)}
$('select').onchange = () => selectRows(visible(),$('select').checked)
$('all').onclick = $('changed').onclick = e => {
  changed = e.currentTarget.id === 'changed'
  $('all').setAttribute('aria-pressed',!changed)
  $('changed').setAttribute('aria-pressed',changed)
  render()
}
$('refresh').onclick = () => refresh(0)
function dialog(title) {
  $('title').textContent = title
  content.replaceChildren()
  if (!modal.open) modal.showModal()
}
$('close').onclick = () => modal.close()
async function browse(stack = []) {
  const here = stack.at(-1)
  dialog(here || '选择授权目录')
  content.textContent = '正在读取…'
  try {
    const dirs = here ? await api('folders',{path:here}) : await api('roots')
    content.replaceChildren()
    if (here) add(content,'button','‹  返回上一级').onclick = () => browse(stack.slice(0,-1))
    for (const dir of dirs) {
      const button = add(content,'button',here ? dir.split('/').pop() : dir)
      button.prepend(icon('folder'))
      button.onclick = () => browse([...stack,dir])
    }
    if (!dirs.length) add(content,'p',here ? '没有可进入的子目录' : '暂无可读目录，请管理员在应用中心为批量重命名授权目录，检查用户权限并重启应用。')
    if (here) {
      const use = add(content,'button','使用此目录')
      use.className = 'primary'
      use.onclick = () => useDirectory(here)
    }
  } catch(e) {content.textContent = e.message}
}
function useDirectory(folder) {
  previewController?.abort()
  path = folder
  $('openCurrent').hidden = !path
  $('path').textContent = $('path').title = path
  excluded.clear()
  rows = []
  snapshot = null
  modal.close()
  render()
  refresh(0)
}

const sdkReady = (async () => {
  const {TrimApp} = await import('./vendor/trim-web-app.js')
  const sdk = new TrimApp({appName:'BatchRename'})
  await sdk.ready()
  return sdk
})()
// SDK 0.7 probes the extension host for up to 5s. Keep the popup click
// within the browser's user activation window by waiting before enabling it.
for (const id of ['open','authorize']) $(id).disabled = true
$('open').textContent = '正在连接飞牛…'
const picker = Promise.race([
  sdkReady,
  new Promise(resolve => setTimeout(() => resolve(null), 10000))
]).catch(() => null)
picker.then(() => {
  $('open').textContent = '选择目录'
  for (const id of ['open','authorize']) $(id).disabled = false
})

const sidebarGroup = ['myFiles','otherShare','external','remote','favorites','team']
function standalonePicker(sdk) {
  const state = Array.from(crypto.getRandomValues(new Uint8Array(16)),
    byte => byte.toString(16).padStart(2,'0')).join('')
  const target = 'batchrename-' + state
  const features = 'popup=yes,width=760,height=680,resizable=yes,scrollbars=yes'
  const popup = window.open('about:blank',target,features)
  if (!popup) throw Error('请允许浏览器弹出授权窗口')
  return new Promise((resolve,reject) => {
    function finish(paths, error) {
      clearInterval(check)
      clearTimeout(timeout)
      window.removeEventListener('message',receive)
      if (error) {
        popup.close()
        reject(error)
      } else resolve(paths)
    }
    function receive(event) {
      if (event.origin !== location.origin || event.source !== popup ||
          event.data?.type !== 'BatchRename:auth') return
      const result = event.data.result
      if (result?.state !== state || result.appName !== 'BatchRename' ||
          result.method !== 'pickUserFile') return
      finish(result.status === 'success' && !result.error ? result.path : null)
    }
    window.addEventListener('message',receive)
    const check = setInterval(() => { if (popup.closed) finish() },500)
    const timeout = setTimeout(() => finish(null,Error('授权超时')),300000)
    sdk.openAppAuth('pickUserFile',{
      appName:'BatchRename', directory:true, sidebarGroup, state,
      redirectUri:new URL('auth-callback.html',document.baseURI).pathname
    },{target,features}).catch(error => finish(null,error))
  })
}

async function openFolder(folder) {
  closeMenus()
  try {
    const sdk = await picker
    if (!sdk?.openFileManager || sdk.isStandaloneWeb) {
      toast('请在飞牛桌面或客户端内打开文件管理器')
      return
    }
    await sdk.openFileManager(folder)
  } catch {
    toast('无法打开目录，请检查目录是否存在及访问权限')
  }
}
$('openCurrent').onclick = () => openFolder(path)

async function chooseDirectory() {
  document.querySelector('main').inert = document.querySelector('header').inert = true
  try {
    const sdk = await picker
    if (!sdk) return browse()
    let paths
    if (sdk.isStandaloneWeb) {
      paths = await standalonePicker(sdk)
    } else {
      const result = await sdk.pickUserFile({
        directory:true, multiple:false, title:'选择目录', okText:'确认授权', sidebarGroup
      })
      if (!result || result.code) return
      paths = result.data
    }
    if (Array.isArray(paths) && paths.length === 1 && typeof paths[0] === 'string' && paths[0].startsWith('/')) {
      useDirectory(paths[0].replace(/\/+$/, ''))
    }
  } catch (error) {
    if (/cancel|abort|取消/i.test(error.message || error)) return
    toast('飞牛授权窗口不可用，已切换到已授权目录')
    return browse()
  } finally {
    document.querySelector('main').inert = document.querySelector('header').inert = false
  }
}
let menuVersion = 0
function closeMenus() {
  menuVersion++
  $('directories').hidden = $('searchList').hidden = true
  for (const id of ['choose','recentSearch']) $(id).setAttribute('aria-expanded',false)
}
function reuse(kind, value) {
  closeMenus()
  if (kind === 'directory') return useDirectory(value)
  modal.close()
  $('searchText').value = value
  $('searchText').focus()
  refresh(0)
}
async function toggleMenu(kind) {
  const directory = kind === 'directory'
  const menu = directory ? $('directories') : $('searchList')
  const list = directory ? $('directoryList') : menu
  const trigger = directory ? $('choose') : $('recentSearch')
  const opening = menu.hidden
  closeMenus()
  if (!opening) return
  const current = menuVersion
  menu.hidden = false
  trigger.setAttribute('aria-expanded',true)
  list.textContent = '正在读取…'
  try {
    const records = await api('history',{kind})
    if (current !== menuVersion) return
    list.replaceChildren()
    if (!records.length) {
      add(list,'small',directory ? '暂无最近应用的目录' : '暂无最近搜索')
      return
    }
    add(list,'small',directory ? '最近应用的目录' : '最近搜索')
    for (const {value} of records.slice(0,10)) {
      const row = directory ? add(list,'div') : list
      const button = add(row,'button',value)
      button.type = 'button'
      button.onclick = () => reuse(kind,value)
      if (directory) {
        row.className = 'directory-row'
        const open = add(row,'button')
        open.className = 'open-folder'
        open.title = '在飞牛文件管理器中打开 ' + value
        open.setAttribute('aria-label',open.title)
        open.append(icon('external'))
        open.onclick = () => openFolder(value)
      }
    }
  } catch(e) {if (current === menuVersion) list.textContent = e.message}
}
$('choose').onclick = () => toggleMenu('directory')
$('open').onclick = $('authorize').onclick = () => {closeMenus(); chooseDirectory()}
$('recentSearch').onclick = () => toggleMenu('search')
$('searchText').oninput = closeMenus
for (const event of ['pointerdown','focusin']) {
  document.addEventListener(event,e => {
    if (!e.target.closest('.dropdown:has(.menu:not([hidden]))')) closeMenus()
  })
}
document.addEventListener('keydown',e => {
  if (e.key === 'Escape' && !modal.open) {
    if (!$('directories').hidden) $('choose').focus()
    if (!$('searchList').hidden) $('searchText').focus()
    closeMenus()
  }
  if (e.key === 'ArrowDown' && e.target === $('searchText') && $('searchList').hidden) {
    e.preventDefault()
    toggleMenu('search')
  }
})


async function mutate(action, request, button, after) {
  if (busy || !request) return
  if (action === 'apply') modal.close()
  busy = true
  version++
  clearTimeout(timer)
  pendingPreview = null
  previewController?.abort()
  document.querySelector('main').inert = document.querySelector('header').inert = true
  modal.inert = true
  setLoading(button,true)
  $('stats').textContent = action === 'apply' ? '正在应用…' : '正在撤回…'
  try {
    const result = await api(action, request)
    last = action === 'apply' ? result.id : null
    toast((last ? '已重命名 ' : '已撤回 ') + result.count + ' 项')
    excluded.clear()
    if (last) {form.reset(); format = ''}
  } catch(e) {toast(e.message)}
  finally {
    busy = false
    document.querySelector('main').inert = document.querySelector('header').inert = false
    modal.inert = false
    setLoading(button,false)
    if (after) after()
    refresh(0)
  }
}
$('apply').onclick = () => mutate('apply',snapshot,$('apply'))
function undo(id, button, after) {
  if (busy || !id) return
  if (confirm('确定撤回此批次？文件被修改或原名称已占用时将停止。')) mutate('undo',{id},button,after)
}
$('undo').onclick = () => undo(last,$('undo'))
let historyKind, historyVersion = 0, filterTimer
const placeholders = {rename:'搜索目录、原名称、新名称或状态', directory:'搜索目录路径', search:'搜索历史内容'}
function switchHistory(kind) {
  historyKind = kind
  for (const button of document.querySelectorAll('[data-kind]')) {
    button.setAttribute('aria-pressed',button.dataset.kind === kind)
  }
  $('filter').value = ''
  $('filter').placeholder = placeholders[kind]
  historyPage()
}
async function loadChanges(detail, record, offset = 0) {
  const version = historyVersion
  const status = add(detail,'p','正在读取…')
  try {
    const {changes,more} = await api('history-detail',{id:record.id,offset})
    if (version !== historyVersion || !detail.isConnected) return
    status.remove()
    for (const change of changes) {
      const item = add(detail,'p',change.path.slice(record.root.length+1)+' → '+change.new)
      if (change.temporary) add(item,'small','临时名称 '+change.temporary)
    }
    if (more) {
      const button = add(detail,'button','加载更多明细')
      button.onclick = () => {
        button.remove()
        loadChanges(detail,record,offset + changes.length)
      }
    }
  } catch(e) {
    status.textContent = e.message
    add(status,'button','重试').onclick = () => {
      status.remove()
      loadChanges(detail,record,offset)
    }
  }
}
function historyRow(record, kind, offset) {
  const row = add(content,'div')
  row.className = 'history-row'
  const time = new Date(record.stamp*1000).toLocaleString()
  const actions = add(row,'div')
  actions.className = 'actions'
  if (kind === 'rename') {
    const detail = add(row,'details')
    const summary = add(detail,'summary',time+' · '+record.count+' 项 · '+record.status)
    summary.prepend(icon('down'))
    add(detail,'small',record.root)
    detail.ontoggle = () => {
      if (!detail.open) return
      detail.ontoggle = null
      loadChanges(detail,record)
    }
    if (record.canUndo) {
      const button = add(actions,'button','撤回该批次')
      button.prepend(icon('undo'))
      button.onclick = () => undo(record.id,button,() => {
        if (!$('historyTools').hidden && historyKind === 'rename') historyPage(offset)
      })
    }
  } else {
    const button = add(row,'button',record.value)
    button.className = 'reuse'
    button.title = kind === 'directory' ? '使用此目录' : '使用此搜索内容'
    button.onclick = () => reuse(kind,record.value)
    add(row,'small',time)
  }
  const remove = add(actions,'button','删除')
  remove.className = 'link danger'
  remove.onclick = async () => {
    if (!confirm(kind === 'rename' ? '删除此批次记录？文件名保持不变，删除后无法再撤回或查看明细。' : '删除这条历史记录？')) return
    const current = historyVersion
    remove.disabled = true
    try {
      await api('delete-history',{kind,id:record.id})
      if (kind === 'rename' && last === record.id) {
        last = null
        $('undo').hidden = true
      }
      if (current === historyVersion) historyPage(offset)
    } catch(e) {
      remove.disabled = false
      alert(e.message)
    }
  }
}
async function historyPage(offset = 0) {
  clearTimeout(filterTimer)
  const current = ++historyVersion, kind = historyKind
  content.textContent = '正在读取…'
  try {
    const query = $('filter').value
    const {records,more} = await api('history',{kind,offset,query,paged:true})
    if (current !== historyVersion) return
    content.replaceChildren()
    content.scrollTop = 0
    if (!records.length && offset) return historyPage(offset-20)
    if (!records.length) add(content,'p',query ? '没有匹配的记录' : '暂无记录')
    for (const record of records) historyRow(record,kind,offset)
    const pages = add(content,'div')
    pages.className = 'line'
    if (offset) add(pages,'button','上一页').onclick = () => historyPage(offset-20)
    if (more) add(pages,'button','下一页').onclick = () => historyPage(offset+20)
  } catch(e) {if (current === historyVersion) content.textContent = e.message}
}
$('filter').oninput = () => {
  historyVersion++
  clearTimeout(filterTimer)
  filterTimer = setTimeout(() => historyPage(),180)
}
document.querySelectorAll('[data-kind]').forEach(b => b.onclick = () => switchHistory(b.dataset.kind))
$('history').onclick = () => {
  dialog('历史记录')
  modal.classList.add('history')
  $('historyTools').hidden = false
  switchHistory('rename')
}
modal.onclose = () => {
  historyVersion++
  clearTimeout(filterTimer)
  modal.classList.remove('history')
  $('historyTools').hidden = true
}
modal.oncancel = e => { if (busy) e.preventDefault() }
render()
refresh()
