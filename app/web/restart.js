/** @fileoverview 本机重启控件。只有新服务实例通过数据库健康检查才提示成功。 */
(() => {
  'use strict';
  const button = document.createElement('button');
  button.type = 'button';
  button.id = 'service-restart';
  button.title = '重启本机工作台服务，已保存的数据会保留';
  button.innerHTML = '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true">' +
      '<path d="M20 10a8.2 8.2 0 1 0-.9 6M20 4v6h-6"/></svg><span>重启服务</span>';
  document.querySelector('.user .mode').after(button);

  /** @return {Promise<string|null>} 当前实例标识，普通启动模式没有标识。 */
  async function instance() {
    const response = await fetch('/api/v1/health', {
      cache: 'no-store', mode: 'same-origin', signal: AbortSignal.timeout(2500)
    });
    if (!response.ok || (await response.json()).status !== 'ok') {
      throw new Error('健康检查失败');
    }
    return response.headers.get('X-Workbench-Instance');
  }

  /** @param {string} previous @return {Promise<boolean>} */
  async function waitForRestart(previous) {
    const deadline = Date.now() + 30000;
    while (Date.now() < deadline) {
      await new Promise(resolve => setTimeout(resolve, 450));
      // 切换进程期间短暂断连属于预期行为，禁止重发重启请求。
      const current = await instance().catch(() => null);
      if (current && current !== previous) return true;
    }
    return false;
  }

  /** 保留工作台上的临时任务和统计日，仅重新读取后端数据。 @return {Promise<void>} */
  async function restart() {
    if (button.disabled) return;
    const text = button.querySelector('span');
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
    text.textContent = '正在重启';
    try {
      const previous = await instance();
      if (!previous) {
        show('启用一键重启', '<p>当前服务由外部命令启动。请在原终端按 Ctrl+C 停止它，再从仓库根目录运行以下命令。</p>' +
            '<div class="note"><code>uv run python -m app.server --port ' +
            safe(location.port || '80') + '</code></div><p>刷新页面后，就可以直接点击「重启服务」。</p>');
        return;
      }
      const response = await fetch('/api/v1/service/restart', {
        method: 'POST', mode: 'same-origin', signal: AbortSignal.timeout(5000),
        headers: {'X-Workbench-Instance': previous}
      });
      if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        toast(error.detail || '未能发起重启，请检查服务状态');
        return;
      }
      toast('已请求重启，正在等待服务恢复…');
      if (await waitForRestart(previous)) {
        window.dispatchEvent(new Event('workbench:restarted'));
        toast('服务已重启，连接已恢复');
      } else {
        show('等待服务恢复超时', '<p>30 秒内未检测到健康的新进程。请检查启动终端中的错误信息，服务恢复后刷新本页。</p>');
      }
    } catch {
      toast('暂时无法连接服务，请检查启动终端');
    } finally {
      button.disabled = false;
      button.removeAttribute('aria-busy');
      text.textContent = '重启服务';
    }
  }

  button.addEventListener('click', restart);
})();
