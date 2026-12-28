const {test} = require('node:test');
const assert = require('node:assert/strict');
const {spawnSync} = require('node:child_process');
const html = require('node:fs').readFileSync(__dirname + '/web_ui.html', 'utf8');
const code = html.slice(html.indexOf('const installers ='), html.indexOf('async function copyMcp'));
const build = require('node:vm').runInNewContext(code + '\ninstallCommand');
const url = "https://example.invalid/mcp?a='&b=$HOME";
const clients = {
  Codex: ['codex','mcp','add','mem0','--url',url,'--bearer-token-env-var','MEM0_MCP_TOKEN'],
  WillDeep: ['willdeep','mcp','add','--transport','http','--bearer-env','MEM0_MCP_TOKEN','mem0',url],
  'Claude Code': ['claude','mcp','add','--transport','http','--scope','user','mem0',url,'--header','Authorization: Bearer fake input'],
};
for (const shell of ['bash','zsh']) for (const [name,args] of Object.entries(clients)) {
  test(`${name} in ${shell}`, () => {
    const command = build(name,url);
    const script = `PATH=/nonexistent; ${args[0]}() { printf '%s\\n' ${args[0]} "$@"; }; ${command}`;
    const run = (input,env={}) => spawnSync('/bin/'+shell,['-f','-c',script],{input,encoding:'utf8',env});
    for (const result of [run('fake input\n'),run('',{MEM0_MCP_TOKEN:'fake input'})]) {
      assert.equal(result.status,0,result.stderr);
      assert.deepEqual(result.stdout.replace(/^API Key: \n/,'').trimEnd().split('\n'),args);
    }
    assert.notEqual(run('\n').status,0);
    assert.equal(build(name,''),'');
  });
}
