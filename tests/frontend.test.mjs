import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {runInNewContext} from 'node:vm'
import {setImmediate} from 'node:timers/promises'

const source = readFileSync(new URL('../app/www/app.js', import.meta.url), 'utf8')

// Exercise the actual event handlers with deterministic timers and delayed responses.
function app() {
  const nodes = new Map(), requests = [], timers = new Set()
  function element(tag) {
    return {
      tag, children:[], isConnected:true, attrs:{}, classList:{add() {}}, setAttribute(key, value) {this.attrs[key] = value},
      append(...children) { this.children.push(...children) },
      prepend(child) { this.children.unshift(child) },
      replaceChildren(...children) { this.children = children },
      remove() { this.isConnected = false },
      querySelector:lookup, close() {}, showModal() {}
    }
  }
  function lookup(id) {
    if (!nodes.has(id)) nodes.set(id,element(id))
    return nodes.get(id)
  }
  const fields = 'search replace regex sensitive all scope type recursive number'.split(' ')
  lookup('rules').elements = Object.fromEntries(fields.map(id => [id,lookup(id)]))
  const context = {
    document:{
      getElementById:lookup, querySelector:lookup, querySelectorAll:() => [],
      createElement:element, createDocumentFragment:element, addEventListener() {}
    },
    confirm:() => true,
    AbortController,
    setTimeout(fn, delay) {
      if (delay < 10000) timers.add(fn)
      return fn
    },
    clearTimeout(fn) { timers.delete(fn) },
    fetch(url, {body, signal}) {
      return new Promise(resolve => requests.push({
        url, data:JSON.parse(body), signal,
        respond:result => resolve({ok:true, json:async () => result})
      }))
    }
  }
  runInNewContext(source, context)
  function tick() {
    for (const fn of [...timers]) {
      timers.delete(fn)
      fn()
    }
  }
  return {lookup, requests, tick, context}
}

test('slow preview keeps only the latest pending rule and rejects stale responses', async () => {
  const {lookup, requests, tick, context} = app()
  context.useDirectory('/root')
  tick()
  for (const search of ['a','ab','abc']) {
    lookup('search').value = search
    lookup('rules').oninput()
    tick()
  }
  assert.equal(requests.length,1)
  requests[0].respond({rows:[], digest:'old'})
  await setImmediate()
  assert.equal(requests.length,2)
  assert.equal(requests[1].data.options.search,'abc')
  assert.equal(lookup('apply').disabled,true)
  requests[1].respond({rows:[{name:'abc',new:'x',path:'/root/abc',active:true}],digest:'new'})
  await setImmediate()
  assert.equal(lookup('apply').disabled,false)
  lookup('apply').onclick()
  assert.equal(requests[2].data.digest,'new')
})

test('history loads details on first expansion and requests the next page on demand', async () => {
  const {lookup, requests} = app()
  lookup('history').onclick()
  requests[0].respond({records:[{id:7, root:'/root', count:101, stamp:0, status:'已完成'}]})
  await setImmediate()
  const detail = lookup('content').children[0].children.find(n => n.tag === 'details')
  assert.equal(requests.length,1)
  detail.open = true
  detail.ontoggle()
  assert.equal(requests[1].url,'api/history-detail')
  assert.deepEqual(requests[1].data,{id:7,offset:0})
  requests[1].respond({changes:Array(100).fill({path:'/root/a',new:'b'}),more:true})
  await setImmediate()
  detail.children.at(-1).onclick()
  assert.deepEqual(requests[2].data,{id:7,offset:100})
  requests[2].respond({changes:[{path:'/root/z',new:'x',temporary:'tmp'}],more:false})
  await setImmediate()
  assert.equal(detail.children.at(-1).children[0].textContent,'临时名称 tmp')
})

test('pending apply disables its button and ignores repeated clicks', async () => {
  const {lookup, requests, tick, context} = app()
  context.useDirectory('/root')
  tick()
  requests[0].respond({rows:[{name:'a',new:'b',path:'/root/a',active:true}],digest:'d'})
  await setImmediate()
  assert.equal(lookup('apply').disabled,false)
  lookup('apply').onclick()
  assert.equal(requests.length,2)
  assert.equal(requests[1].url,'api/apply')
  assert.equal(lookup('apply').disabled,true)
  assert.equal(lookup('apply').attrs['aria-busy'],'true')
  lookup('apply').onclick()
  assert.equal(requests.length,2)
  requests[1].respond({id:3,count:1})
  await setImmediate()
  assert.equal(lookup('apply').attrs['aria-busy'],'false')
  tick()
  requests[2].respond({rows:[{name:'a',new:'b',path:'/root/a',active:true}],digest:'d'})
  await setImmediate()
  assert.equal(lookup('apply').disabled,false)
  assert.equal(requests.length,3)
})

test('pending history undo stays in the dialog, disables its button and refreshes the list after responding', async () => {
  const {lookup, requests} = app()
  lookup('history').onclick()
  requests[0].respond({records:[{id:7, root:'/root', count:2, stamp:0, status:'已完成', canUndo:true}]})
  await setImmediate()
  const actions = lookup('content').children[0].children.find(n => n.tag === 'div')
  const undoButton = actions.children.find(n => n.tag === 'button')
  assert.equal(undoButton.textContent,'撤回该批次')
  undoButton.onclick()
  assert.equal(requests.length,2)
  assert.equal(requests[1].url,'api/undo')
  assert.deepEqual(requests[1].data,{id:7})
  assert.equal(undoButton.disabled,true)
  assert.equal(undoButton.attrs['aria-busy'],'true')
  undoButton.onclick()
  assert.equal(requests.length,2)
  requests[1].respond({id:7,count:2})
  await setImmediate()
  assert.equal(undoButton.attrs['aria-busy'],'false')
  assert.equal(requests[2].url,'api/history')
  requests[2].respond({records:[{id:7, root:'/root', count:2, stamp:0, status:'已撤回', canUndo:false}]})
  await setImmediate()
  assert.equal(lookup('content').children[0].children.find(n => n.tag === 'div').children.some(n => n.textContent === '撤回该批次'),false)
})
