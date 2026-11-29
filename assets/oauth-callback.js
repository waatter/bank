(async function () {
  'use strict';
  const node = document.getElementById('oauthStatus');
  const params = new URLSearchParams(location.search);
  history.replaceState(null, '', location.pathname);
  try {
    if (params.has('error')) throw new Error('机构未完成本次授权，请返回后重新发起。');
    const client = new window.TroposSandboxClient();
    await client.connect(client.lastPersona || 'A');
    const result = await client.request('/api/integrations/authorization/complete', {method:'POST',body:{state:params.get('state'),code:params.get('code') || params.get('auth_code')}});
    node.textContent = result.message;
  } catch (error) { node.textContent = error.message || '授权请求已失效，请重新发起。'; }
})();
