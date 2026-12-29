// Local test only. Use Playwright 1.65.1 with Chrome and a built console.
const { chromium } = require('../console/node_modules/playwright')
const { spawn } = require('node:child_process')
const assert = require('node:assert/strict')
const path = require('node:path')
const { once } = require('node:events')
const { setTimeout: delay } = require('node:timers/promises')
const origin = 'http://127.0.0.1:18765'
const fixture = spawn(path.resolve(__dirname, '../.venv/bin/python'), ['preview_console.py'], {
  cwd: __dirname, stdio: ['ignore','ignore','pipe'],
})
process.on('exit', () => fixture.kill())
for (const signal of ['SIGINT','SIGTERM']) process.on(signal, () => process.exit(0))
const pages = ['overview','memories','namespaces','tokens','connect','exports','imports','backup','audit','settings']
const empty = { namespaces:{namespaces:[],available:true}, tokens:{tokens:[]}, memories:{results:[]}, exports:{jobs:[]}, audit:{events:[],next:null}, providers:{chat:{provider:'compatible',base:'',model:'',has_key:false},embedding:{provider:'compatible',base:'',model:'',has_key:false}} }
async function exercise(browser, width) {
  const page = await browser.newPage({viewport:{width,height:width===375?812:900},isMobile:width===375,hasTouch:width===375})
  page.setDefaultTimeout(4000)
  const errors=[]
  page.on('pageerror', e=>errors.push(e.name))
  let mode='ok', writes=0
  const button=name=>page.getByRole('button',{name,exact:true}).first()
  const visible=text=>page.getByText(text,{exact:false}).first().waitFor()
  await page.route('**/*', async route=>{
    const req=route.request(), url=new URL(req.url())
    if(url.origin!==origin) return route.abort()
    if(!url.pathname.startsWith('/api/')) return route.continue()
    const key=url.pathname.slice(5)
    if(mode==='slow') await delay(600)
    if(mode===403 || mode===500) return route.fulfill({status:mode,json:{}})
    if(mode==='empty' && empty[key]) return route.fulfill({json:empty[key]})
    if(key==='import') {
      if(!req.postDataJSON().preview) writes++
      if(mode==='pause') await delay(900)
      return route.fulfill({json:{accepted:1,skipped:0}})
    }
    return route.continue()
  })
  const go=async (name,scenario='ok')=>{
    mode=scenario
    await page.goto(`${origin}/?test=${scenario}-${name}#${name}`)
    await page.locator('main h1').waitFor()
  }
  for(const name of pages){
    if(!['imports','backup'].includes(name)) {
      await go(name,'slow'); await page.locator('main [role=status]').first().waitFor()
      for(const status of [403,500]) {
        await go(name,status); await visible(status===403?'无访问权限':'操作失败')
        mode='ok'; await button('刷新').click()
        await page.locator('main [role=alert]').first().waitFor({state:'hidden'})
      }
      await go(name,'empty'); await page.waitForLoadState('networkidle')
      if(!['overview','connect','settings'].includes(name)) await visible('暂无记录')
      assert.ok((await page.locator('main').innerText()).length>12)
    }
    await go(name); await page.waitForLoadState('networkidle')
    assert.equal(await page.locator('[role=alert]').count(),0)
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
    assert.deepEqual(errors,[])
    console.log('PASS',width,name)
  }
  const confirm=async (label,accept)=>{
    const pop=page.waitForEvent('dialog').then(d=>accept?d.accept():d.dismiss())
    await Promise.all([pop,button(label).click()])
  }
  await go('namespaces'); await confirm('归档',false); assert.equal(await button('恢复').count(),0)
  await confirm('归档',true); await visible('已归档'); await confirm('恢复',true); await visible('操作成功')
  await button('恢复').waitFor({state:'hidden'})
  await go('tokens'); await confirm('撤销',false); await confirm('轮换密钥',false)
  await confirm('禁用',true); await button('启用').waitFor(); await button('启用').click(); await button('禁用').waitFor()
  await go('memories'); await confirm('删除',false)
  await go('imports')
  const upload=()=>page.locator('input[type=file]').setInputFiles({name:'data.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify([{memory:'sample',namespace:'work'}]))})
  for(const status of [403,500]) {mode=status;await upload();await visible(status===403?'无访问权限':'操作失败')}
  mode='pause';await upload();await button('取消').click();await visible('已取消预览')
  mode='ok';await upload();await visible('可导入');await confirm('确认导入',false);assert.equal(writes,0)
  mode='pause';await confirm('确认导入',true);await button('取消').click();await visible('已停止发送')
  mode='ok';await upload();await visible('可导入');await confirm('确认导入',true);await visible('已导入')
  await go('overview');await visible('引擎就绪');mode=500;await button('刷新').click();await visible('引擎未就绪')
  assert.deepEqual(errors,[]);await page.close();console.log('INTERACTIONS PASS',width)
}
async function run(){
  let started = false
  for await (const chunk of fixture.stderr.iterator({destroyOnReturn:false})) {
    if (chunk.toString().includes('Uvicorn running on')) {
      started = true
      break
    }
  }
  assert.ok(started && fixture.exitCode === null, 'Local test fixture could not bind to its port')
  fixture.stderr.resume()
  const browser=await chromium.launch({channel:'chrome',headless:true})
  try { for(const width of [1440,375]) await exercise(browser,width) } finally { await browser.close() }
  console.log('BROWSER ACCEPTANCE PASS')
  if(!process.env.RECALL_KEEP_PREVIEW) fixture.kill()
  await once(fixture,'exit')
}
run().catch(error=>{console.error(error.message.slice(0,500),error.stack.split('\n').filter(l=>l.includes('browser-check.cjs')).join('\n'));process.exit(1)})
