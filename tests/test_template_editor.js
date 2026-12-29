// 直接执行桌面端编辑逻辑，用内存元素与拦截的请求模拟刷新和切库。
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");

function editor() {
  const nodes = new Map();
  const requests = [];
  function el(id) {
    if (!nodes.has(id)) {
      nodes.set(id, {
        value: "", style: {}, dataset: {}, focus() {},
        classList: { contains: () => true, add() {}, remove() {}, toggle() {} },
        querySelector: () => el(id + "-pre"),
      });
    }
    return nodes.get(id);
  }
  const ui = vm.createContext({
    document: { getElementById: el }, showToast() {}, nowTimeLabel: () => "",
    fetch: async (url, options) => {
      requests.push({ url, ...options });
      return { ...ui.response, json: async () => ui.response.data };
    },
  });
  const file = join(__dirname, "../src/exphub/web/static/js/template.js");
  vm.runInContext(readFileSync(file, "utf8"), ui);
  return { ui, el, requests };
}

function snapshot(repo) {
  return {
    repo_path: "E:/" + repo, repo_exists: true, custom_file_exists: true,
    template_markdown: "# " + repo, template_etag: repo + "-模板",
    custom_workflow_hint_exists: true, workflow_hint_source: "repo-custom",
    custom_workflow_hint: repo + "规则", workflow_hint: repo + "生效内容",
    workflow_etag: repo + "-规则", workflow_hint_mode: "extend",
  };
}

test("切库隔离两种草稿，切回恢复正文和模式，刷新后独立处理冲突", async () => {
  const { ui, el, requests } = editor();
  const a = snapshot("甲 库");
  const b = snapshot("乙库");
  ui.renderEntryTemplate(a);
  ui.enterEntryTemplateEditMode();
  ui.enterWorkflowHintEditMode();
  el("tpl-editor").value = "# 草稿";
  el("wf-composition").value = "replace";
  ui.renderEntryTemplate(b);
  assert.equal(el("tpl-editor").value, b.template_markdown);
  assert.equal(el("tpl-workflow-hint").value, b.custom_workflow_hint);
  assert.equal(el("wf-composition").value, "extend");
  await ui.saveWorkflowHint();
  await ui.saveEntryTemplate();
  assert.equal(requests.length, 0);
  ui.renderEntryTemplate(a);
  assert.equal(el("tpl-editor").value, "# 草稿");
  assert.equal(el("wf-composition").value, "replace");
  const changed = { ...a, template_etag: "外部", template_markdown: "# 最新内容" };
  ui.response = { ok: true, data: changed };
  await ui.loadEntryTemplate();
  await ui.loadEntryTemplate();
  assert.equal(el("tpl-editor").value, "# 草稿");
  assert.equal(el("tpl-conflict").hidden, false);
  assert.equal(el("btn-tpl-save").disabled, true);
  assert.equal(el("btn-wf-save").disabled, false);
  ui.response = { ok: true, data: { ...changed, workflow_hint_mode: "replace", workflow_etag: "新模式" } };
  await ui.saveWorkflowHint();
  assert.equal(requests.at(-1).headers["If-Match"], a.workflow_etag);
  assert.equal(el("tpl-conflict").hidden, false);
  ui.discardEntryTemplateDraft();
  assert.equal(el("tpl-editor").value, "# 最新内容");
  assert.equal(el("tpl-conflict").hidden, true);
});

test("未刷新直接保存撞上外部修改，核对后才能使用新版本重新提交", async () => {
  const { ui, el, requests } = editor();
  const old = snapshot("中文库");
  const current = { ...old, workflow_etag: "更新", custom_workflow_hint: "外部版本" };
  ui.renderEntryTemplate(old);
  ui.enterWorkflowHintEditMode();
  el("tpl-workflow-hint").value = "我的修改";
  ui.updateWorkflowHintEditorState();
  ui.response = { status: 412, data: { current } };
  await ui.saveWorkflowHint();
  assert.equal(requests[0].headers["If-Match"], old.workflow_etag);
  assert.equal(el("tpl-workflow-hint").value, "我的修改");
  assert.equal(el("wf-conflict").hidden, false);
  await ui.saveWorkflowHint();
  assert.equal(requests.length, 1);
  ui.keepTemplateDraft("wf");
  ui.response = { ok: true, data: { ...current, custom_workflow_hint: "我的修改", workflow_etag: "已写入" } };
  await ui.saveWorkflowHint();
  assert.equal(requests[1].headers["If-Match"], current.workflow_etag);
  assert.equal(el("wf-conflict").hidden, true);
  assert.equal(el("tpl-workflow-hint").readOnly, true);
});

test("保存期间继续输入，迟到的响应只更新对应仓库的已保存版本", async () => {
  const { ui, el } = editor();
  const a = snapshot("甲库");
  const b = snapshot("乙库");
  ui.renderEntryTemplate(a);
  ui.enterEntryTemplateEditMode();
  el("tpl-editor").value = "# 第一次保存";
  ui.updateEntryTemplateEditorState();
  let finish;
  ui.fetch = () => new Promise(resolve => { finish = data => resolve({ ok: true, json: async () => data }); });
  const saved = { ...a, template_markdown: "# 第一次保存", template_etag: "新模板" };
  const first = ui.saveEntryTemplate();
  el("tpl-editor").value = a.template_markdown;
  ui.updateEntryTemplateEditorState();
  finish(saved);
  await first;
  assert.equal(el("tpl-editor").value, a.template_markdown);
  assert.equal(el("btn-tpl-save").disabled, false);
  assert.equal(el("tpl-conflict").hidden, true);
  const second = ui.saveEntryTemplate();
  ui.renderEntryTemplate(b);
  ui.enterEntryTemplateEditMode();
  el("tpl-editor").value = "乙库新输入";
  finish(a);
  await second;
  assert.equal(el("tpl-editor").value, "乙库新输入");
  assert.equal(el("tpl-editor").readOnly, false);
  assert.equal(el("tpl-workflow-hint").value, b.custom_workflow_hint);
});
