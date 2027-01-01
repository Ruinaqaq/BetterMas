"""SignFlow 手动凭据进入下一步前校验的前端回归测试。"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETTINGS_JS = ROOT / "src" / "bettermas" / "ui" / "settings.js"
I18N_DIR = ROOT / "src" / "bettermas" / "i18n"


def test_signflow_next_step_waits_for_manual_credential_validation():
    source = SETTINGS_JS.read_text(encoding="utf-8")
    assert "async function validateSignflowManualCredentials" in source
    assert "await validateSignflowManualCredentials(editor)" in source
    assert "const goNext = async () =>" in source
    assert "const goStep = async index =>" in source
    assert "/signflow/credentials/validate" in source
    assert "bettermas-sf-editor-token-error" in source
    assert "credentialValidating" in source


def test_signflow_manual_validation_helper_blocks_invalid_token():
    node = shutil.which("node")
    if not node:
        pytest_skip("node is required for SignFlow manual validation regression")
    source = SETTINGS_JS.read_text(encoding="utf-8")
    start = source.index("      function signflowManualTokens")
    end = source.index("      async function saveSignflowAccount", start)
    helper = source[start:end]
    script = r"""
const fs = require('fs');
const source = fs.readFileSync(process.argv[1], 'utf8');
const start = source.indexOf('      function signflowManualTokens');
const end = source.indexOf('      async function saveSignflowAccount', start);
if (start < 0 || end < 0) throw new Error('manual credential helper not found');
const helper = source.slice(start, end);
const fields = [
  { field: 'SklandToken' },
  { field: 'MiyousheToken' },
  { field: 'CloudGenshinToken' },
  { field: 'KuroToken' },
  { field: 'TaygedoToken' },
];
const requests = [];
let focused = '';
const panel = {
  request: async (method, url, body) => {
    requests.push({ method, url, body });
    const token = body.tokens.SklandToken;
    if (token === '1234') {
      return {
        ok: true,
        data: {
          code: 200,
          data: { items: { SklandToken: { valid: false, message: '凭据长度过短' } } },
        },
      };
    }
    return {
      ok: true,
      data: { code: 200, data: { items: { SklandToken: { valid: true } } } },
    };
  },
};
const signflow = {
  editor: {
    step: 1,
    tokens: { SklandToken: '1234' },
    credentialErrors: {},
  },
  editorError: '',
  credentialValidating: false,
};
const t = key => key;
const nextTick = fn => fn();
const document = {
  getElementById: id => ({ focus: () => { focused = id; } }),
};
const factory = new Function(
  'SIGNFLOW_TOKEN_FIELDS',
  'signflow',
  'panel',
  't',
  'nextTick',
  'document',
  helper + '; return { validateSignflowManualCredentials, signflowManualTokens };'
);
const { validateSignflowManualCredentials } = factory(
  fields,
  signflow,
  panel,
  t,
  nextTick,
  document
);
(async () => {
  const invalid = await validateSignflowManualCredentials(signflow.editor);
  if (invalid !== false) throw new Error('invalid credential should block next step');
  if (signflow.editor.credentialErrors.SklandToken !== '凭据长度过短') {
    throw new Error('field error was not recorded');
  }
  if (signflow.editorError !== 'settings.signflow.credentialFixBeforeNext') {
    throw new Error('editor error was not set');
  }
  if (!focused) throw new Error('invalid field was not focused');
  if (requests.length !== 1 || requests[0].url !== '/signflow/credentials/validate') {
    throw new Error('validation endpoint was not called');
  }
  signflow.editor.tokens.SklandToken = 'valid-long-token';
  const valid = await validateSignflowManualCredentials(signflow.editor);
  if (valid !== true) throw new Error('valid credential should pass');
  if (Object.keys(signflow.editor.credentialErrors).length !== 0) {
    throw new Error('stale credential error was not cleared');
  }
  if (signflow.editorError !== '') throw new Error('editor error was not cleared');
  console.log('ok');
})().catch(error => {
  console.error(error);
  process.exit(1);
});
"""
    result = subprocess.run(
        [node, "-e", script, str(SETTINGS_JS)],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_signflow_manual_validation_i18n_keys_present_in_all_locales():
    keys = (
        "plugins.bettermas.config.settings.signflow.credentialFormatInvalid",
        "plugins.bettermas.config.settings.signflow.credentialFixBeforeNext",
        "plugins.bettermas.config.settings.signflow.credentialValidateFailed",
    )
    for name in ("zh-CN", "en-US", "ja-JP"):
        locale = json.loads((I18N_DIR / f"{name}.json").read_text(encoding="utf-8"))
        for key in keys:
            assert isinstance(locale.get(key), str) and locale[key].strip()


def pytest_skip(reason: str) -> None:
    import pytest

    pytest.skip(reason)
