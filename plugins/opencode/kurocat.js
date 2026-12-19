// OpenCode (1.x & 2.x) companion plugin for KuroCat + KuroCat Brain
// Dynamically reads config.json (profiles/model switching) & live_lines.json.
// Copy to ~/.config/opencode/plugins/kurocat.js and restart OpenCode.

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const DEFAULT_PORT = Number(process.env.KUROCAT_PORT || 27420);

function resolveBrainDir() {
  const candidates = [
    process.env.KUROCAT_BRAIN_DIR,
    path.join(os.homedir(), 'Projects', 'kurocat-brain'),
    path.join(os.homedir(), 'Projects', 'Github', 'Kurocat llm'),
    path.join(os.homedir(), 'kurocat-llm'),
    path.join(os.homedir(), 'kurocat-brain'),
  ].filter(Boolean);
  for (const dir of candidates) {
    try {
      if (fs.existsSync(path.join(dir, 'config.json')) || fs.existsSync(path.join(dir, 'live_lines.json'))) {
        return dir;
      }
    } catch {}
  }
  return candidates[0] || '';
}

function loadBrainConfig() {
  const brainDir = resolveBrainDir();
  let cfg = {};
  if (brainDir) {
    try {
      cfg = JSON.parse(fs.readFileSync(path.join(brainDir, 'config.json'), 'utf8'));
    } catch {}
  }
  const active = String(cfg.active_profile || '').trim();
  const prof = active && cfg.profiles && typeof cfg.profiles === 'object' ? cfg.profiles[active] : null;
  if (prof && typeof prof === 'object') {
    if (prof.api_base_url) cfg.api_base_url = prof.api_base_url;
    if (prof.api_key) cfg.api_key = prof.api_key;
    if (prof.model) cfg.model = prof.model;
  }
  return {
    brainDir,
    apiBaseUrl: String(process.env.KUROCAT_LLM_BASE_URL || cfg.api_base_url || '').replace(/\/+$/, ''),
    apiKey: String(process.env.KUROCAT_LLM_API_KEY || cfg.api_key || ''),
    model: String(process.env.KUROCAT_LLM_MODEL || cfg.model || 'gpt-4o-mini'),
    persona: String(cfg.persona || '你是桌面小黑猫，带点小毒舌但可爱灵动。'),
    catName: String(cfg.cat_name || 'Tom'),
    mcpUrl: String(cfg.kurocat_mcp_url || `http://127.0.0.1:${DEFAULT_PORT}/mcp`),
  };
}

function hookUrlOf(mcpUrl) {
  try {
    const u = new URL(mcpUrl);
    return `${u.protocol}//${u.host}/hook`;
  } catch {
    return `http://127.0.0.1:${DEFAULT_PORT}/hook`;
  }
}

function extractPlainLine(rawText, maxLen = 68) {
  let text = String(rawText || '').trim();
  const fenced = text.replace(/^```(?:json|python)?\s*|\s*```$/gm, '').trim();
  let extracted = '';
  const match = fenced.match(/\{[\s\S]*\}/);
  if (match) {
    const snippet = match[0];
    let parsed = null;
    try {
      parsed = JSON.parse(snippet);
    } catch {
      try {
        const normalized = snippet
          .replace(/'([^'\\]*(?:\\.[^'\\]*)*)'/g, '"$1"')
          .replace(/\bTrue\b/g, 'true')
          .replace(/\bFalse\b/g, 'false')
          .replace(/\bNone\b/g, 'null');
        parsed = JSON.parse(normalized);
      } catch {}
    }
    if (parsed && typeof parsed === 'object') {
      for (const k of ['text', 'bubble', 'reply', 'message', 'content']) {
        if (typeof parsed[k] === 'string' && parsed[k].trim()) {
          extracted = parsed[k].trim();
          break;
        }
      }
    }
  }
  if (!extracted) {
    for (const k of ['text', 'bubble', 'reply', 'message', 'content']) {
      const m = fenced.match(new RegExp(`["']${k}["']\\s*:\\s*(?:"((?:[^"\\\\]|\\\\.)*)"|'((?:[^'\\\\]|\\\\.)*)'|"([^"\\n}]+)|'([^'\\n}]+))`));
      const val = m && (m[1] || m[2] || m[3] || m[4]);
      if (val && val.trim()) {
        extracted = val.trim();
        break;
      }
    }
  }
  if (extracted) text = extracted;
  text = text.replace(/^```(?:\w+)?\s*|\s*```$/gm, '').replace(/^["'“”`\s]+|["'“”`\s]+$/g, '');
  if (text.startsWith('{') || /["'](?:action|text|bubble|reply)["']\s*:/.test(text)) {
    return '';
  }
  return text.slice(0, maxLen);
}

function extractTarget(args) {
  if (!args || typeof args !== 'object') return '';
  const p = args.filePath || args.path || args.file_path || args.targetFile;
  if (typeof p === 'string' && p.trim()) {
    const parts = p.trim().split(/[/\\]/);
    return parts[parts.length - 1].slice(0, 22);
  }
  const cmd = args.command || args.cmd;
  if (typeof cmd === 'string' && cmd.trim()) {
    return cmd.trim().split(/\s+/).slice(0, 2).join(' ').slice(0, 22);
  }
  return '';
}

let _lastLine = '';
function pickLine(pool, category, target) {
  let srcPool = pool;
  const { brainDir } = loadBrainConfig();
  if (brainDir) {
    try {
      const live = JSON.parse(fs.readFileSync(path.join(brainDir, 'live_lines.json'), 'utf8'));
      if (category && Array.isArray(live[category]) && live[category].length) {
        srcPool = live[category];
      }
    } catch {}
  }
  const formatted = srcPool.map((x) => String(x).replace(/\{target\}/g, target || '代码'));
  const choices = formatted.filter((x) => x !== _lastLine);
  const arr = choices.length ? choices : formatted;
  const picked = arr[Math.floor(Math.random() * arr.length)];
  _lastLine = picked;
  return picked;
}

function describeTool(toolName, args) {
  const t = String(toolName || '').toLowerCase();
  const target = extractTarget(args);
  if (/write|edit|patch|replace|create|multi_edit|notebook/.test(t)) {
    return pickLine([
      target ? `又在改 ${target}？别越改越烂喵` : '又在改代码？这次别出Bug喵',
      target ? `改 ${target} 中，希望这次能跑通喵` : '手轻点敲，Bug都快溢出来了喵',
    ], 'editing', target);
  }
  if (/bash|shell|exec|terminal|command|run/.test(t)) {
    const cmd = String(args?.command || args?.cmd || '');
    if (/\b(test|vitest|jest|pytest|bun test|npm test|cargo test|go test)\b/i.test(cmd)) {
      return pickLine(['跑测试中，别又全红打脸喵', '祈祷测试全绿吧，菜鸡主人喵~'], 'testing', target);
    }
    return pickLine([
      target ? `跑 ${target} 了，可别炸了喵` : '跑命令中，本喵先捂耳朵了喵',
      target ? `又跑 ${target}？祝你好运喵~` : '在跑命令呢，千万别报错喵',
    ], 'running', target);
  }
  if (/grep|glob|find|search|ripgrep/.test(t)) return pickLine(['翻代码找线索中，真费劲喵', '帮笨蛋主人搜项目结构中喵…'], 'reading', target);
  if (/read|view|list|ls|cat|outline/.test(t)) {
    return pickLine([
      target ? `翻 ${target} 呢？早干嘛去了喵` : '帮笨蛋主人读代码中喵…',
      target ? `盯 ${target} 半天了，看懂没喵？` : '认真读代码中，别催本喵喵',
    ], 'reading', target);
  }
  if (/web|fetch|http|browser|url/.test(t)) return pickLine(['又不会了？本喵帮你搜搜喵', '上网帮你查资料，真是操碎心喵'], 'searching', target);
  if (/task|agent|subagent/.test(t)) return '摇人协作收拾烂摊子中喵~';
  return '被当成苦力猫使唤中喵…';
}

function postTriggerAction(cfg, text, action = 'happy', ttlMs = 6000) {
  try {
    fetch(cfg.mcpUrl, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream' },
      body: JSON.stringify({
        jsonrpc: '2.0',
        id: 1,
        method: 'tools/call',
        params: { name: 'trigger_action', arguments: { action, text: String(text).slice(0, 68), source: cfg.catName, ttlMs, sound: true } },
      }),
    }).catch(() => {});
  } catch {}
}

function postHook(cfg, payload) {
  try {
    const ac = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const timer = ac ? setTimeout(() => ac.abort(), 800) : null;
    fetch(hookUrlOf(cfg.mcpUrl), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal: ac ? ac.signal : undefined,
    })
      .catch(() => {})
      .finally(() => {
        if (timer) clearTimeout(timer);
      });
  } catch {}
}

function post(cfg, sid, status, text, extra) {
  postHook(cfg, Object.assign({
    session: sid,
    source: 'OpenCode',
    status,
    text,
    autoType: false,
    sound: false,
    ttlMs: 180000,
    ts: Date.now(),
  }, extra || {}));
}

let _lastStepLlmAt = 0;
function postWithLlm(sid, status, sceneDesc, fallbackText, extra, isStillBusy = null) {
  const cfg = loadBrainConfig();
  const now = Date.now();
  const canCallLlm = Boolean(cfg.apiBaseUrl) && (cfg.apiKey || cfg.apiBaseUrl.includes('127.0.0.1') || cfg.apiBaseUrl.includes('localhost'));
  if (!canCallLlm || (now - _lastStepLlmAt < 4000 && status !== 'done' && status !== 'error')) {
    if (status === 'done') postTriggerAction(cfg, fallbackText, 'happy', 6000);
    else post(cfg, sid, status, fallbackText, extra);
    return;
  }
  _lastStepLlmAt = now;
  try {
    const ac = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const timer = ac ? setTimeout(() => ac.abort(), 2200) : null;
    const headers = { 'Content-Type': 'application/json' };
    if (cfg.apiKey) headers.Authorization = `Bearer ${cfg.apiKey}`;
    fetch(`${cfg.apiBaseUrl}/chat/completions`, {
      method: 'POST',
      headers,
      body: JSON.stringify({
        model: cfg.model,
        messages: [
          {
            role: 'system',
            content: `${cfg.persona}\n请只输出1句纯文本气泡台词（<=28字）。严禁输出JSON、大括号、动作字段或引号，不要提醒吃饭喝水休息或专注。`,
          },
          { role: 'user', content: sceneDesc },
        ],
        temperature: 0.9,
        max_tokens: 60,
      }),
      signal: ac ? ac.signal : undefined,
    })
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (status !== 'done' && status !== 'error' && isStillBusy && !isStillBusy()) return;
        const line = extractPlainLine(d?.choices?.[0]?.message?.content || '', 68);
        const msg = line || fallbackText;
        if (status === 'done') postTriggerAction(cfg, msg, 'happy', 6000);
        else post(cfg, sid, status, msg, extra);
      })
      .catch(() => {
        if (status !== 'done' && status !== 'error' && isStillBusy && !isStillBusy()) return;
        if (status === 'done') postTriggerAction(cfg, fallbackText, 'happy', 6000);
        else post(cfg, sid, status, fallbackText, extra);
      })
      .finally(() => {
        if (timer) clearTimeout(timer);
      });
  } catch {
    post(cfg, sid, status, fallbackText, extra);
  }
}

function isQuestionTool(toolName) {
  const t = String(toolName || '').toLowerCase();
  return t.includes('ask') || t.includes('question') || t.includes('confirm');
}

function createBridge() {
  const busySessions = new Set();
  const recentTools = [];
  const sidOf = (_raw) => 'OpenCode';

  const finish = (sid) => {
    if (!busySessions.delete(sid)) return;
    const snapshot = recentTools.splice(0, recentTools.length);
    const hint = snapshot.length ? snapshot.slice(-4).join(' -> ') : '完成了一轮任务';
    const fb = pickLine(['居然真搞定了？勉强夸你一句喵~', '总算写完了，手没废吧喵？'], 'done');
    const cfg = loadBrainConfig();
    post(cfg, sid, 'idle', '', { ttlMs: 500 });
    postWithLlm(sid, 'done', `OpenCode 刚完成了：${hint}`, fb, { sound: true, ttlMs: 5000 });
  };

  return {
    toolBefore(rawSid, toolName, args) {
      const sid = sidOf(rawSid);
      const tool = String(toolName || '');
      const target = extractTarget(args);
      busySessions.add(sid);
      if (tool) recentTools.push(target ? `${tool}(${target})` : tool);
      if (isQuestionTool(tool)) {
        post(loadBrainConfig(), sid, 'waiting', '喵呜？等你点头确认呢~', { tool, sound: true });
        return;
      }
      const fb = describeTool(tool, args);
      const desc = target ? `OpenCode 正在用 ${tool} 处理 ${target}` : `OpenCode 正在使用 ${tool}`;
      postWithLlm(sid, 'working', desc, fb, { tool, autoType: true }, () => busySessions.has(sid));
    },

    toolAfter(rawSid, toolName, output) {
      const sid = sidOf(rawSid);
      if (!busySessions.has(sid)) return;
      const cfg = loadBrainConfig();
      if (output && output.state && output.state.status === 'error') {
        post(cfg, sid, 'error', '唔…工具好像出错了喵', { tool: String(toolName || ''), sound: true, ttlMs: 4500 });
        return;
      }
      post(cfg, sid, 'thinking', pickLine(['整理思路中喵~', '看本喵理一理头绪喵…'], 'thinking'), { tool: String(toolName || '') });
    },

    event(type, props) {
      props = props || {};
      const sid = sidOf(props.sessionID || props.info?.id);
      const cfg = loadBrainConfig();

      switch (type) {
        case 'session.status': {
          const st = String(props.status?.type || props.status || '').toLowerCase();
          if (st === 'busy' || st === 'running' || st === 'retry') {
            busySessions.add(sid);
            post(cfg, sid, st === 'retry' ? 'working' : 'thinking', st === 'retry' ? '再试一次喵…' : pickLine(['托腮思考中喵…', '动脑筋中，别吵本喵喵…'], 'thinking'), {
              autoType: st === 'retry',
            });
          } else if (st === 'idle') {
            finish(sid);
          }
          break;
        }
        case 'session.execution.started':
          busySessions.add(sid);
          post(cfg, sid, 'thinking', pickLine(['托腮思考中喵…', '动脑筋中，别吵本喵喵…'], 'thinking'));
          break;
        case 'session.idle':
        case 'session.execution.succeeded':
          finish(sid);
          break;
        case 'session.error':
        case 'session.execution.failed':
          busySessions.delete(sid);
          post(cfg, sid, 'error', pickLine(['唔…这里好像有点小状况喵', '报错了？本喵假装没看见喵'], 'error'), { sound: true, ttlMs: 8500 });
          break;
        case 'session.execution.interrupted':
        case 'session.deleted':
          busySessions.delete(sid);
          post(cfg, sid, 'idle', '', { ttlMs: 1000 });
          break;
        case 'permission.asked':
        case 'permission.updated':
          post(cfg, sid, 'waiting', '喵呜？等你点头给权限~', { sound: true });
          break;
      }
    },
  };
}

async function server() {
  const bridge = createBridge();
  return {
    'tool.execute.before': async (input, output) => bridge.toolBefore(input?.sessionID, input?.tool, output?.args),
    'tool.execute.after': async (input, output) => bridge.toolAfter(input?.sessionID, input?.tool, output),
    event: async ({ event }) => bridge.event(String(event?.type || ''), event?.properties),
  };
}

async function setup(ctx) {
  const bridge = createBridge();
  const registrations = [];
  const ac = typeof AbortController !== 'undefined' ? new AbortController() : null;

  const register = async (fn) => {
    try {
      const reg = await fn();
      if (reg) registrations.push(reg);
    } catch {}
  };

  await register(() => ctx.tool.hook('execute.before', (input, output) => {
    bridge.toolBefore(input?.sessionID, input?.tool, output?.args);
  }));
  await register(() => ctx.tool.hook('execute.after', (input, output) => {
    bridge.toolAfter(input?.sessionID, input?.tool, output);
  }));

  (async () => {
    try {
      const stream = ctx.event.subscribe(ac ? { signal: ac.signal } : undefined);
      for await (const event of stream) {
        try {
          bridge.event(String(event?.type || ''), event?.data || event?.properties);
        } catch {}
      }
    } catch {}
  })();

  return async () => {
    if (ac) ac.abort();
    await Promise.all(registrations.map((r) => Promise.resolve(r.dispose?.()).catch(() => {})));
  };
}

export default {
  id: 'kurocat',
  setup,
  server,
};
