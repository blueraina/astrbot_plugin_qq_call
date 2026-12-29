// SPDX-License-Identifier: GPL-3.0-only
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createController } from './controller.mjs';
import { createHostTransport, createHttpServer, loadToken, parseSettings } from './http.mjs';
import fs from 'node:fs';
let local;
const socketFile = '/app/napcat/logs/.alice-call/control.sock';

let controller = null, server = null, settings = null, restoreMentionDisplayNames = null;
export async function plugin_init(ctx) {
  if (controller || server) throw new Error('Koishi RTC QQ bridge is already initialized');
  settings = parseSettings(process.env, path.dirname(fileURLToPath(import.meta.url)));
  const token = loadToken(settings);
  controller = createController({ session: ctx.core?.context?.session,
    core: ctx.core, selfInfo: ctx.core?.selfInfo, mediaEnabled: settings.mediaEnabled,
    ...createHostTransport(settings, token) });
  const pins = JSON.parse(fs.readFileSync(path.join(path.dirname(settings.tokenFile), 'accounts.json'),'utf8'));
  if (!/^[1-9]\d{4,15}$/.test(pins.owner) || !/^[1-9]\d{4,15}$/.test(pins.bot)) throw Error('Missing account pins');
  server = createHttpServer(controller, token, {callback:true});
  try {
    await new Promise((resolve, reject) => {
      server.once('error', reject); server.listen(settings.controlPort, settings.controlHost, resolve);
    });
    controller.start();
    // Local AstrBot audio-only API. Never publish an unauthenticated HTTP endpoint.
    if (fs.existsSync(socketFile)) fs.unlinkSync(socketFile);
    local = createHttpServer(controller, token, {pins});
    await new Promise((ok, fail) => {
      local.once('error',fail);
      local.listen(socketFile, ok);
    });
    fs.chmodSync(socketFile,0o600);
    ctx.logger?.info(`Koishi RTC QQ bridge listening on ${settings.controlHost}:${settings.controlPort}; media=${settings.mediaEnabled}`);
  } catch (error) { await plugin_cleanup(); throw error; }
}
export async function plugin_cleanup() {
  restoreMentionDisplayNames?.(); restoreMentionDisplayNames = null;
  if (local?.listening) {
    local.closeAllConnections?.();
    await new Promise(resolve => local.close(resolve));
  }
  local = null;
  await controller?.stop(); controller = null;
  if (server?.listening) {
    server.closeAllConnections?.();
    await new Promise(resolve => server.close(resolve));
  }
  server = null; settings = null;
}
export const plugin_get_config = async () => ({ controlHost: settings?.controlHost ?? '127.0.0.1',
  controlPort: settings?.controlPort ?? 6110, mediaEnabled: settings?.mediaEnabled ?? false });
export const plugin_config_ui = [];
