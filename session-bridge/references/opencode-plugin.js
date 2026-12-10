/**
 * session-bridge thin plugin for OpenCode v2.
 *
 * Strictly fail-open: never throws into the OpenCode plugin pipeline.
 * Runs read-only delta check via ~/.config/shared-skills/session-bridge/scripts/bridge.py
 * once per new user turn on top-level sessions, injecting a compact brief into
 * the latest user message ONLY when another harness has unread updates.
 */

import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const BRIDGE_SCRIPT = path.join(
  os.homedir(),
  '.config',
  'shared-skills',
  'session-bridge',
  'scripts',
  'bridge.py',
);
const MARKER = '[session-bridge]';

// Cache per-session metadata & last checked user message index to avoid redundant spawns
// across multiple tool-loop invocations within the same turn.
const sessionMetaCache = new Map();
const lastCheckedUserCount = new Map();

function runBridgeHook(eventName, payload) {
  if (!fs.existsSync(BRIDGE_SCRIPT)) return null;
  try {
    const raw = execFileSync(
      'python3',
      [BRIDGE_SCRIPT, 'hook', 'opencode', eventName],
      {
        input: JSON.stringify(payload),
        encoding: 'utf8',
        timeout: 2500,
        stdio: ['pipe', 'pipe', 'ignore'],
      },
    );
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

async function getSessionMeta(ctx, sessionID) {
  if (!sessionID) return null;
  if (sessionMetaCache.has(sessionID)) return sessionMetaCache.get(sessionID);
  if (!ctx?.session || typeof ctx.session.get !== 'function') return null;
  try {
    const sess = await ctx.session.get({ sessionID });
    if (sess && typeof sess === 'object') {
      const meta = {
        isChild: Boolean(sess.parentID),
        directory: sess.directory || sess.path || process.cwd(),
      };
      sessionMetaCache.set(sessionID, meta);
      return meta;
    }
  } catch {
    return null;
  }
  return null;
}

function findLastUserMessage(messages) {
  if (!Array.isArray(messages)) return { msg: null, userCount: 0 };
  let userCount = 0;
  let last = null;
  for (const m of messages) {
    if (m && m.role === 'user') {
      userCount += 1;
      last = m;
    }
  }
  return { msg: last, userCount };
}

function hasBridgeMarker(msg) {
  if (!msg || !Array.isArray(msg.content)) return false;
  return msg.content.some(
    (p) => p && p.type === 'text' && typeof p.text === 'string' && p.text.includes(MARKER),
  );
}

async function setup(ctx) {
  if (!ctx || !ctx.session || typeof ctx.session.hook !== 'function') return;

  const onContext = async (event) => {
    try {
      const sessionID = event?.sessionID;
      const messages = event?.messages;
      if (!sessionID || !Array.isArray(messages) || !messages.length) return;

      const meta = await getSessionMeta(ctx, sessionID);
      if (meta?.isChild) return;

      const { msg: lastUser, userCount } = findLastUserMessage(messages);
      if (!lastUser || !Array.isArray(lastUser.content)) return;
      if (hasBridgeMarker(lastUser)) return;
      if (lastCheckedUserCount.get(sessionID) === userCount) return;
      lastCheckedUserCount.set(sessionID, userCount);

      const res = runBridgeHook('context', {
        sessionID,
        directory: meta?.directory || process.cwd(),
      });
      const text = res && typeof res.injectText === 'string' ? res.injectText.trim() : '';
      if (!text) return;

      lastUser.content.unshift({ type: 'text', text });
    } catch {
      // Fail-open: never disrupt OpenCode request flow
    }
  };

  try {
    await ctx.session.hook('context', onContext);
  } catch (err) {
    console.error('[session-bridge] hook registration failed:', err);
  }
}

export default {
  id: 'session-bridge',
  setup,
};
