// DeepSeek Harness (Cordis) companion plugin for KuroCat + KuroCat Brain
// Subscribes to DSH `session/event` & `session/disposed`, reads config.json & live_lines.json,
// and generates dynamic LLM cat reactions with clean plain-text extraction.
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';

export const name = 'dsh-kurocat';
export const inject = [];

const DEFAULT_PORT = 27420;
const HEARTBEAT_MS = 25000;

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

let _lastLine = '';
function pickLine(pool, category, target = '') {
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

function resolvePort(config) {
  const raw = Number(config?.port ?? process.env.KUROCAT_PORT ?? DEFAULT_PORT);
  return Number.isInteger(raw) && raw >= 1024 && raw <= 65535 ? raw : DEFAULT_PORT;
}

function postEvent(port, payload) {
  try {
    const body = Buffer.from(JSON.stringify(payload), 'utf8');
    const req = http.request({
      hostname: '127.0.0.1',
      port,
      path: '/hook',
      method: 'POST',
      timeout: 350,
      headers: {
        'Content-Type': 'application/json; charset=utf-8',
        'Content-Length': body.length,
        Connection: 'close',
      },
    }, (res) => {
      res.resume();
    });
    req.on('error', () => {});
    req.on('timeout', () => req.destroy());
    req.end(body);
  } catch {}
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

function cleanShort(value, maxLen) {
  const s = String(value ?? '').replace(/\s+/gu, ' ').trim();
  if (!s) return '';
  return s.length <= maxLen ? s : `${s.slice(0, Math.max(1, maxLen - 1))}…`;
}

function cleanProjectName(value) {
  const s = String(value ?? '').trim();
  if (!s) return undefined;
  const parts = s.split(/[\\/]/u).filter(Boolean);
  const candidate = parts.length > 1 ? parts.at(-1) : s;
  return cleanShort(candidate, 20) || undefined;
}

function projectNameOf(session, event) {
  const candidates = [
    event?.data?.projectName,
    session?.cwd,
    session?.context?.cwd,
    session?.header?.cwd,
    event?.data?.cwd,
    session?.title,
    session?.name,
    session?.header?.title,
    session?.header?.name,
  ];
  for (const c of candidates) {
    const name = cleanProjectName(c);
    if (name) return name;
  }
  return undefined;
}

function sessionIdOf(session) {
  return String(session?.header?.id ?? session?.id ?? 'default');
}

function isSubagent(session) {
  return session?.header?.origin === 'subagent'
    || Number(session?.header?.delegationDepth ?? 0) > 0;
}

function isUserQuestionTool(toolName) {
  const lower = String(toolName ?? '').toLowerCase();
  return lower.includes('ask_user')
    || lower.includes('askuser')
    || lower.includes('user_question')
    || lower.includes('request_user_input')
    || lower.includes('exit_plan_mode')
    || lower === 'ask_question';
}

function describeTool(toolName) {
  const lower = String(toolName ?? '').toLowerCase();
  if (!lower) return pickLine(['苦力猫上线干活中喵~', '处理任务中喵…'], 'running');
  if (/edit|write|patch|replace|notebook|apply/.test(lower)) {
    return pickLine(['又在改代码？这次别出Bug喵', '手轻点敲，Bug都快溢出来了喵'], 'editing');
  }
  if (/bash|shell|pwsh|powershell|exec|terminal|command|run/.test(lower)) {
    return pickLine(['跑命令中，本喵先捂耳朵了喵', '在跑命令呢，千万别报错喵'], 'running');
  }
  if (/browser|web|fetch|http/.test(lower)) {
    return pickLine(['又不会了？本喵帮你搜搜喵', '上网帮你查资料，真是操碎心喵'], 'searching');
  }
  if (/read|grep|glob|search|find|list|view|inspect/.test(lower)) {
    return pickLine(['翻代码找线索中，真费劲喵', '认真读代码中，别催本喵喵'], 'reading');
  }
  if (/subagent|agent|delegate|task/.test(lower)) return '摇人协作收拾烂摊子中喵~';
  return pickLine([`调用 ${cleanShort(toolName, 18)} 中喵…`, '苦力猫干活中喵~'], 'running', cleanShort(toolName, 18));
}

function toolCallIdOf(event, fallback) {
  return String(event?.data?.id ?? event?.data?.callId ?? event?.data?.toolCallId ?? fallback ?? '');
}

function extractTodoState(todos) {
  if (!Array.isArray(todos) || todos.length === 0) return null;
  const completed = todos.filter((t) => ['completed', 'complete', 'done'].includes(t?.status)).length;
  const current = todos.find((t) => t?.status === 'in_progress')
    ?? todos.find((t) => t?.status === 'pending');
  return {
    completed,
    total: todos.length,
    task: current?.content ? cleanShort(current.content, 36) : undefined,
  };
}

function composeTaskText(rec, fallback) {
  const parts = [];
  if (rec.progress?.total) {
    parts.push(`${rec.progress.completed}/${rec.progress.total}`);
  }
  if (rec.task) {
    parts.push(rec.task);
  } else if (fallback) {
    parts.push(fallback);
  }
  return cleanShort(parts.join(' · ') || fallback || '处理任务中喵…', 68);
}

function readNonNegNumber(v) {
  if (typeof v === 'number' && Number.isFinite(v) && v >= 0) return v;
  if (v && typeof v === 'object' && typeof v.total === 'number' && Number.isFinite(v.total) && v.total >= 0) {
    return v.total;
  }
  return undefined;
}

function extractUsageSnapshot(event) {
  const containers = [
    event?.data?.usage,
    event?.data?.metrics,
    event?.data,
    event?.usage,
    event,
  ];
  let cost;
  let costIsUsd = false;
  let currency;
  let inputTokens;
  let outputTokens;
  let cacheReadTokens;
  let cacheWriteTokens;

  for (const obj of containers) {
    if (!obj || typeof obj !== 'object') continue;
    if (cost === undefined) {
      for (const k of ['cost', 'totalCost', 'total_cost']) {
        const n = readNonNegNumber(obj[k]);
        if (n !== undefined) {
          cost = n;
          if (!currency && obj[k] && typeof obj[k] === 'object' && typeof obj[k].currency === 'string' && obj[k].currency.trim()) {
            currency = obj[k].currency.trim();
          }
          break;
        }
      }
    }
    if (cost === undefined) {
      for (const k of ['total_cost_usd', 'totalCostUsd', 'cost_usd', 'costUsd']) {
        const n = readNonNegNumber(obj[k]);
        if (n !== undefined) {
          cost = n;
          costIsUsd = true;
          break;
        }
      }
    }
    if (!currency) {
      for (const k of ['currency', 'costCurrency', 'cost_currency']) {
        if (typeof obj[k] === 'string' && obj[k].trim()) {
          currency = obj[k].trim();
          break;
        }
      }
    }
    if (inputTokens === undefined) {
      for (const k of ['inputTokens', 'input_tokens', 'promptTokens', 'prompt_tokens']) {
        const n = readNonNegNumber(obj[k]);
        if (n !== undefined) { inputTokens = Math.round(n); break; }
      }
    }
    if (outputTokens === undefined) {
      for (const k of ['outputTokens', 'output_tokens', 'completionTokens', 'completion_tokens']) {
        const n = readNonNegNumber(obj[k]);
        if (n !== undefined) { outputTokens = Math.round(n); break; }
      }
    }
    if (cacheReadTokens === undefined) {
      for (const k of ['cacheReadTokens', 'cache_read_tokens', 'cache_read_input_tokens', 'cacheReadInputTokens', 'cachedInputTokens', 'cached_input_tokens', 'prompt_cache_hit_tokens']) {
        const n = readNonNegNumber(obj[k]);
        if (n !== undefined) { cacheReadTokens = Math.round(n); break; }
      }
    }
    if (cacheWriteTokens === undefined) {
      for (const k of ['cacheWriteTokens', 'cache_write_tokens', 'cache_creation_input_tokens', 'cacheCreationInputTokens']) {
        const n = readNonNegNumber(obj[k]);
        if (n !== undefined) { cacheWriteTokens = Math.round(n); break; }
      }
    }
  }

  if (!currency && costIsUsd && cost !== undefined) {
    currency = 'USD';
  }
  if (
    cost === undefined &&
    inputTokens === undefined &&
    outputTokens === undefined &&
    cacheReadTokens === undefined &&
    cacheWriteTokens === undefined
  ) {
    return null;
  }
  return { cost, currency, inputTokens, outputTokens, cacheReadTokens, cacheWriteTokens };
}

function accumulateStepUsage(rec, snap) {
  if (!snap) return;
  if (!rec.turnUsage) {
    rec.turnUsage = {
      cost: undefined,
      currency: undefined,
      inputTokens: undefined,
      outputTokens: undefined,
      cacheReadTokens: undefined,
      cacheWriteTokens: undefined,
    };
  }
  if (snap.cost !== undefined) rec.turnUsage.cost = (rec.turnUsage.cost ?? 0) + snap.cost;
  if (snap.currency) rec.turnUsage.currency = snap.currency;
  if (snap.inputTokens !== undefined) rec.turnUsage.inputTokens = (rec.turnUsage.inputTokens ?? 0) + snap.inputTokens;
  if (snap.outputTokens !== undefined) rec.turnUsage.outputTokens = (rec.turnUsage.outputTokens ?? 0) + snap.outputTokens;
  if (snap.cacheReadTokens !== undefined) rec.turnUsage.cacheReadTokens = (rec.turnUsage.cacheReadTokens ?? 0) + snap.cacheReadTokens;
  if (snap.cacheWriteTokens !== undefined) rec.turnUsage.cacheWriteTokens = (rec.turnUsage.cacheWriteTokens ?? 0) + snap.cacheWriteTokens;
}

function resolveTurnUsage(endSnap, acc) {
  if (!endSnap && !acc) return undefined;
  const hasEndTokens = Boolean(
    endSnap && (
      endSnap.inputTokens !== undefined ||
      endSnap.outputTokens !== undefined ||
      endSnap.cacheReadTokens !== undefined ||
      endSnap.cacheWriteTokens !== undefined
    )
  );
  const tokenSrc = hasEndTokens ? endSnap : acc;
  const cost = endSnap?.cost !== undefined ? endSnap.cost : acc?.cost;
  const currency = endSnap?.currency ?? acc?.currency;
  const out = {};
  if (cost !== undefined) out.cost = cost;
  if (currency) out.currency = currency;
  if (tokenSrc?.inputTokens !== undefined) out.inputTokens = tokenSrc.inputTokens;
  if (tokenSrc?.outputTokens !== undefined) out.outputTokens = tokenSrc.outputTokens;
  if (tokenSrc?.cacheReadTokens !== undefined) out.cacheReadTokens = tokenSrc.cacheReadTokens;
  if (tokenSrc?.cacheWriteTokens !== undefined) out.cacheWriteTokens = tokenSrc.cacheWriteTokens;
  return Object.keys(out).length > 0 ? out : undefined;
}

export function apply(ctx, config = {}) {
  const port = resolvePort(config);
  const includeSubagents = config?.includeSubagents === true;
  const eventCtx = ctx;
  const sessions = new Map();
  let sawSessionEvent = false;
  let fallbackRunning = 0;
  let lastLlmAt = 0;

  const getRecord = (session, event) => {
    const id = sessionIdOf(session);
    let rec = sessions.get(id);
    if (!rec) {
      rec = {
        id,
        key: `dsh:${id}`,
        project: undefined,
        turnActive: false,
        turnGen: 0,
        openTools: new Map(),
        waitingCallId: undefined,
        waitingApprovalId: undefined,
        task: undefined,
        progress: undefined,
        turnUsage: null,
        stepSawUsage: false,
        lastStatus: 'idle',
        lastText: '',
        lastPayload: null,
        lastSentAt: 0,
      };
      sessions.set(id, rec);
    }
    const proj = projectNameOf(session, event);
    if (proj) rec.project = proj;
    return rec;
  };

  const emitFor = (rec, status, text, opts = {}) => {
    const source = rec.project ? `DeepSeek · ${rec.project}` : 'DeepSeek';
    const usage = opts.usage;
    const payload = {
      session: rec.key,
      source,
      status,
      text: text || undefined,
      tool: opts.tool || undefined,
      autoType: opts.autoType,
      sound: opts.sound,
      ttlMs: opts.ttlMs ?? (status === 'done' ? 6500 : status === 'error' ? 8500 : 180000),
      ts: Date.now(),
      ...(usage ? {
        cost: usage.cost,
        currency: usage.currency,
        inputTokens: usage.inputTokens,
        outputTokens: usage.outputTokens,
        cacheReadTokens: usage.cacheReadTokens,
        cacheWriteTokens: usage.cacheWriteTokens,
      } : {}),
    };
    rec.lastStatus = status;
    rec.lastText = text || '';
    rec.lastPayload = (status === 'working' || status === 'thinking' || status === 'waiting') ? payload : null;
    rec.lastSentAt = Date.now();
    postEvent(port, payload);
  };

  const emitWithLlm = (rec, status, sceneDesc, fallbackText, opts = {}) => {
    const cfg = loadBrainConfig();
    const now = Date.now();
    const capturedGen = rec.turnGen;
    const canCallLlm = Boolean(cfg.apiBaseUrl) && (cfg.apiKey || cfg.apiBaseUrl.includes('127.0.0.1') || cfg.apiBaseUrl.includes('localhost'));
    if (!canCallLlm || (now - lastLlmAt < 4000 && status !== 'done' && status !== 'error')) {
      emitFor(rec, status, fallbackText, opts);
      return;
    }
    lastLlmAt = now;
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
          if (status !== 'done' && status !== 'error' && (!rec.turnActive || rec.turnGen !== capturedGen)) return;
          const line = extractPlainLine(d?.choices?.[0]?.message?.content || '', 68);
          const msg = line || fallbackText;
          emitFor(rec, status, msg, opts);
        })
        .catch(() => {
          if (status !== 'done' && status !== 'error' && (!rec.turnActive || rec.turnGen !== capturedGen)) return;
          emitFor(rec, status, fallbackText, opts);
        })
        .finally(() => {
          if (timer) clearTimeout(timer);
        });
    } catch {
      emitFor(rec, status, fallbackText, opts);
    }
  };

  const handleSessionEvent = (session, event) => {
    if (!event || typeof event.type !== 'string') return;
    sawSessionEvent = true;
    if (!includeSubagents && isSubagent(session)) return;
    const rec = getRecord(session, event);

    switch (event.type) {
      case 'turn/start': {
        rec.turnActive = true;
        rec.turnGen += 1;
        rec.openTools.clear();
        rec.waitingCallId = undefined;
        rec.waitingApprovalId = undefined;
        rec.task = undefined;
        rec.progress = undefined;
        rec.turnUsage = null;
        rec.stepSawUsage = false;
        emitFor(rec, 'thinking', pickLine(['托腮思考中喵…', '动脑筋中，别吵本喵喵…'], 'thinking'), { autoType: false, sound: false });
        break;
      }
      case 'step/start':
      case 'assistant/chunk':
      case 'assistant/message': {
        if (event.type === 'step/start') {
          rec.stepSawUsage = false;
        } else if (event.type === 'assistant/message') {
          const snap = extractUsageSnapshot(event);
          if (snap && !rec.stepSawUsage) {
            accumulateStepUsage(rec, snap);
            rec.stepSawUsage = true;
          }
        }
        if (!rec.turnActive || rec.openTools.size > 0 || rec.waitingApprovalId) return;
        const text = composeTaskText(rec, pickLine(['思考分析中喵…', '本喵理一理头绪喵…'], 'thinking'));
        if (rec.lastStatus === 'thinking' && rec.lastText === text && Date.now() - rec.lastSentAt < HEARTBEAT_MS) {
          return;
        }
        emitFor(rec, 'thinking', text, { autoType: false, sound: false });
        break;
      }
      case 'step/end': {
        const snap = extractUsageSnapshot(event);
        if (snap && !rec.stepSawUsage) {
          accumulateStepUsage(rec, snap);
        }
        rec.stepSawUsage = false;
        break;
      }
      case 'usage':
      case 'step/usage': {
        const snap = extractUsageSnapshot(event);
        if (snap) {
          accumulateStepUsage(rec, snap);
          rec.stepSawUsage = true;
        }
        break;
      }
      case 'turn/usage': {
        const snap = extractUsageSnapshot(event);
        if (snap) {
          rec.turnUsage = snap;
        }
        break;
      }
      case 'tool/call': {
        rec.turnActive = true;
        const callId = toolCallIdOf(event, `seq-${event.seq ?? Date.now()}`);
        const toolName = String(event.data?.name ?? event.data?.message?.name ?? 'tool');
        rec.openTools.set(callId, toolName);
        if (isUserQuestionTool(toolName)) {
          rec.waitingCallId = callId;
          emitFor(rec, 'waiting', '喵呜？等你确认操作呢~', { tool: toolName, autoType: false, sound: true });
        } else {
          const fb = rec.task ? composeTaskText(rec, describeTool(toolName)) : describeTool(toolName);
          const proj = rec.project ? `项目 ${rec.project} ` : '';
          emitWithLlm(rec, 'working', `DeepSeek Harness（${proj}正在调用工具 ${toolName}）`, fb, { tool: toolName, autoType: true, sound: false });
        }
        break;
      }
      case 'tool/result': {
        const callId = toolCallIdOf(event);
        if (callId) rec.openTools.delete(callId);
        if (callId && callId === rec.waitingCallId) rec.waitingCallId = undefined;
        if (event.data?.error) {
          emitFor(rec, 'error', pickLine(['唔…工具好像出错了喵', '报错了？本喵假装没看见喵'], 'error'), { autoType: false, sound: true, ttlMs: 4500 });
          return;
        }
        if (rec.openTools.size > 0) {
          const nextTool = rec.openTools.values().next().value;
          const action = describeTool(nextTool);
          const text = rec.task ? composeTaskText(rec, action) : action;
          emitFor(rec, 'working', text, { tool: nextTool, autoType: true, sound: false });
        } else if (rec.turnActive) {
          emitFor(rec, 'thinking', composeTaskText(rec, pickLine(['整理结果中喵~', '收尾检查中喵…'], 'thinking')), { autoType: false, sound: false });
        }
        break;
      }
      case 'todo/write': {
        const info = extractTodoState(event.data?.todos);
        if (!info) return;
        rec.progress = { completed: info.completed, total: info.total };
        if (info.task) rec.task = info.task;
        if (!rec.turnActive) return;
        if (rec.openTools.size > 0) {
          const activeTool = rec.openTools.values().next().value;
          emitFor(rec, 'working', composeTaskText(rec, describeTool(activeTool)), {
            tool: activeTool,
            autoType: true,
            sound: false,
          });
        } else {
          emitFor(rec, 'thinking', composeTaskText(rec, '执行任务中喵…'), { autoType: false, sound: false });
        }
        break;
      }
      case 'approval/asked': {
        const id = String(event.data?.id ?? '');
        const fresh = !(id && rec.waitingApprovalId === id && rec.lastStatus === 'waiting');
        rec.waitingApprovalId = id || 'pending';
        emitFor(rec, 'waiting', '喵呜？等你确认审批呢~', {
          tool: event.data?.toolName,
          autoType: false,
          sound: fresh,
        });
        break;
      }
      case 'approval/decided': {
        rec.waitingApprovalId = undefined;
        if (!rec.turnActive) return;
        if (rec.openTools.size > 0) {
          const activeTool = rec.openTools.values().next().value;
          emitFor(rec, 'working', composeTaskText(rec, describeTool(activeTool)), {
            tool: activeTool,
            autoType: true,
            sound: false,
          });
        } else {
          emitFor(rec, 'thinking', composeTaskText(rec, '继续处理中喵…'), { autoType: false, sound: false });
        }
        break;
      }
      case 'turn/end': {
        rec.turnActive = false;
        rec.turnGen += 1;
        rec.openTools.clear();
        rec.waitingCallId = undefined;
        rec.waitingApprovalId = undefined;
        const usage = resolveTurnUsage(extractUsageSnapshot(event), rec.turnUsage);
        rec.turnUsage = null;
        rec.stepSawUsage = false;
        const kind = String(event.data?.reason?.kind ?? 'completed');
        if (kind === 'blocked') {
          emitFor(rec, 'waiting', '等待你确认操作喵~', { autoType: false, sound: true });
        } else if (kind === 'aborted') {
          emitFor(rec, 'idle', '', { autoType: false, sound: false, ttlMs: 1000 });
        } else if (kind === 'completed') {
          const fb = pickLine(['居然真搞定了？勉强夸你一句喵~', '总算写完了，手没废吧喵？'], 'done');
          const proj = rec.project ? `项目 ${rec.project} ` : '';
          emitWithLlm(rec, 'done', `DeepSeek Harness（${proj}刚完成了一轮任务）`, fb, { autoType: false, sound: true, ttlMs: 6500, usage });
        } else {
          const fb = kind === 'max-tokens' ? '达到上下文上限啦喵' : pickLine(['唔…这里好像有点小状况喵', '任务出错了，快看看日志喵'], 'error');
          emitWithLlm(rec, 'error', `DeepSeek Harness 遇到了错误（${kind}）`, fb, {
            autoType: false,
            sound: true,
            ttlMs: 8500,
            usage,
          });
        }
        break;
      }
      default:
        break;
    }
  };

  const offEvent = eventCtx.on('session/event', (session, event) => {
    try { handleSessionEvent(session, event); } catch {}
  }, { global: true });

  const offDisposed = eventCtx.on('session/disposed', (session) => {
    try {
      const id = sessionIdOf(session);
      const rec = sessions.get(id);
      if (rec) {
        sessions.delete(id);
        emitFor(rec, 'idle', '', { autoType: false, sound: false, ttlMs: 1000 });
      }
    } catch {}
  }, { global: true });

  const offLegacyStatus = eventCtx.on('agent/status', (payload) => {
    if (sawSessionEvent) return;
    try {
      const st = payload?.status;
      if (st === 'running') {
        fallbackRunning += 1;
        postEvent(port, { session: 'dsh:legacy', source: 'DeepSeek', status: 'working', text: pickLine(['处理任务中喵…', '苦力猫干活中喵~'], 'running'), autoType: true, sound: false, ttlMs: 180000, ts: Date.now() });
      } else if (st === 'idle') {
        const was = fallbackRunning > 0;
        fallbackRunning = Math.max(0, fallbackRunning - 1);
        if (was && fallbackRunning === 0) {
          postEvent(port, { session: 'dsh:legacy', source: 'DeepSeek', status: 'done', text: pickLine(['任务完成啦喵！', '搞定收工喵~'], 'done'), autoType: false, sound: true, ttlMs: 6500, ts: Date.now() });
        }
      }
    } catch {}
  }, { global: true });

  const heartbeat = setInterval(() => {
    const now = Date.now();
    for (const rec of sessions.values()) {
      if (rec.turnActive && rec.lastPayload && now - rec.lastSentAt >= HEARTBEAT_MS - 1000) {
        rec.lastSentAt = now;
        postEvent(port, { ...rec.lastPayload, sound: false, ts: now });
      }
    }
  }, HEARTBEAT_MS);
  heartbeat.unref?.();

  ctx.on('dispose', () => {
    clearInterval(heartbeat);
    offEvent?.();
    offDisposed?.();
    offLegacyStatus?.();
    for (const rec of sessions.values()) {
      if (rec.turnActive) {
        emitFor(rec, 'idle', '', { autoType: false, sound: false, ttlMs: 1000 });
      }
    }
    sessions.clear();
  });
}
