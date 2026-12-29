// Isolated UI fixture. No access to the gateway or system clipboard.
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const html = fs.readFileSync(path.join(__dirname, 'web_ui.html'), 'utf8');
const fixture = `<script>Object.defineProperty(navigator, 'clipboard', {value: {writeText: async text => {window.testCopy = text}}});</script>`;
const routes = {
  '/': ['text/html', html.replace(/<script[^>]+src="\/vendor\/.*<\/script>/g, '').replace('</head>', fixture + '</head>')],
  '/api/mcp-info': ['application/json', JSON.stringify({endpoint:'http://127.0.0.1:18765/mcp'})],
  '/admin.js': ['application/javascript', fs.readFileSync(path.join(__dirname, 'admin.js'))],
  '/api/providers': ['application/json', JSON.stringify({chat:{provider:'compatible'},embedding:{provider:'compatible'}})],
  '/api/tokens': ['application/json', JSON.stringify({tokens:[]})],
  '/api/status': ['application/json', JSON.stringify({ready:true, llm:{model:'预览'}, embedding:{model:'示例', dimensions:1024}})],
  '/api/memories': ['application/json', '{"results":[]}'],
};
http.createServer((req, res) => {
  if (req.method === 'POST' && req.url === '/api/providers') {
    let raw = '';
    req.on('data', part => { raw += part; });
    req.on('end', () => {
      const body = JSON.parse(raw);
      res.writeHead(200, {'Content-Type': 'application/json'}).end(JSON.stringify(body.action === 'list'
        ? {models: ['demo-chat', 'demo-embedding']} : {chat: {}, embedding: {}}));
    });
    return;
  }
  const route = routes[req.url.split('?')[0]];
  if (!route) return res.writeHead(404).end();
  res.writeHead(200, {'Content-Type': route[0] + '; charset=utf-8'}).end(route[1]);
}).listen(18763, '127.0.0.1');
