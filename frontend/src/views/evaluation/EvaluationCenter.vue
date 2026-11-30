<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue';
import { api, post, put } from '../../api/client';
import { usePlatform } from '../../stores/platform';
import Icon from '../../components/base/ForgeIcon.vue';

type Case = { input: string; expectedOutcome: string; mustContain: string[]; mustNotContain: string[] };
type Dataset = { id: number; name: string; cases: Case[] };
type Result = {
  status: string;
  sessionId?: number;
  answer?: string;
  reason?: string;
  tokensIn?: number;
  tokensOut?: number;
};
type Run = {
  id: number;
  datasetId: number;
  datasetName: string;
  scenarioId: number;
  scenarioName: string;
  scenarioVersion: number;
  modelId: number | null;
  status: string;
  cases: Case[];
  results: Result[];
  passed: number;
  total: number;
  createdAt: string;
};
type EditorCase = { input: string; expectedOutcome: string; mustContain: string; mustNotContain: string };
const app = usePlatform();
const datasets = ref<Dataset[]>([]);
const runs = ref<Run[]>([]);
const selectedDataset = ref<number>();
const selectedScenario = ref<number>();
const selectedModel = ref<number>();
const selectedRun = ref<Run | null>(null);
const editing = ref(false);
const editingId = ref<number | null>(null);
const name = ref('');
const cases = ref<EditorCase[]>([]);
const loading = ref(false);
const saving = ref(false);
const starting = ref(false);
const error = ref('');
let timer: ReturnType<typeof setInterval> | undefined;

const scenarioOptions = computed(() =>
  app.availableScenarios.map((scenario) => ({
    value: scenario.id,
    label: scenario.payload.name,
  })),
);
const datasetOptions = computed(() =>
  datasets.value.map((item) => ({
    value: item.id,
    label: item.name + ' · ' + item.cases.length + ' 条',
  })),
);
const modelOptions = computed(() =>
  app.modelOptions.map((item) => ({
    value: item.id,
    label: item.name,
  })),
);
const stateLabel: Record<string, string> = {
  queued: '等待中',
  running: '执行中',
  passed: '通过',
  failed: '未通过',
  blocked: '需人工处理',
  error: '执行异常',
  completed: '已完成',
  interrupted: '已中断',
};
function label(status: string) {
  return stateLabel[status] ?? status;
}
function newCase(): EditorCase {
  return { input: '', expectedOutcome: '', mustContain: '', mustNotContain: '' };
}
function terms(value: string) {
  return value
    .split('\n')
    .map((item) => item.trim())
    .filter(Boolean);
}
function openEditor(dataset?: Dataset) {
  editingId.value = dataset?.id ?? null;
  name.value = dataset?.name ?? '';
  cases.value = dataset?.cases.map((item) => ({
    input: item.input,
    expectedOutcome: item.expectedOutcome,
    mustContain: item.mustContain.join('\n'),
    mustNotContain: item.mustNotContain.join('\n'),
  })) ?? [newCase()];
  editing.value = true;
}
async function refresh(silent = false) {
  if (!silent) loading.value = true;
  try {
    const [ds, history] = await Promise.all([
      api<{ items: Dataset[] }>('/eval/datasets'),
      api<{ items: Run[] }>('/eval/runs'),
    ]);
    datasets.value = ds.items;
    runs.value = history.items;
    if (selectedRun.value)
      selectedRun.value = history.items.find((item) => item.id === selectedRun.value?.id) ?? null;
    if (selectedDataset.value && !ds.items.some((item) => item.id === selectedDataset.value))
      selectedDataset.value = undefined;
    error.value = '';
  } catch (e) {
    if (!silent) error.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
}
async function save() {
  if (saving.value) return;
  if (!name.value.trim() || !cases.value.length) {
    error.value = '请输入数据集名称和至少一条案例';
    return;
  }
  const items = cases.value.map((item) => ({
    input: item.input.trim(),
    expectedOutcome: item.expectedOutcome.trim(),
    mustContain: terms(item.mustContain),
    mustNotContain: terms(item.mustNotContain),
  }));
  if (
    items.some(
      (item) =>
        !item.input || (!item.expectedOutcome && !item.mustContain.length && !item.mustNotContain.length),
    )
  ) {
    error.value = '每条案例都需要任务及至少一项预期结果或检查规则';
    return;
  }
  saving.value = true;
  try {
    const payload = { name: name.value.trim(), cases: items };
    const data = editingId.value
      ? await put<Dataset>('/eval/datasets/' + editingId.value, payload)
      : await post<Dataset>('/eval/datasets', payload);
    await refresh();
    selectedDataset.value = data.id;
    editing.value = false;
    error.value = '';
    app.toast('数据集已保存');
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    saving.value = false;
  }
}
async function start() {
  if (!selectedDataset.value || !selectedScenario.value || starting.value) return;
  starting.value = true;
  try {
    const run = await post<Run>('/eval/runs', {
      datasetId: selectedDataset.value,
      scenarioId: selectedScenario.value,
      modelId: selectedModel.value ?? null,
    });
    selectedRun.value = run;
    error.value = '';
    app.toast('评测已开始');
    await refresh(true);
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    starting.value = false;
  }
}
onMounted(() => {
  void refresh();
  timer = setInterval(() => {
    if (runs.value.some((item) => item.status === 'running')) void refresh(true);
  }, 3000);
});
onUnmounted(() => {
  if (timer) clearInterval(timer);
});
</script>

<template>
  <main class="page-content enterprise-page eval-page">
    <div class="enterprise-page-inner">
      <div class="page-heading">
        <div>
          <h1>AI 评测</h1>
          <p>用同一组任务检验场景的实际执行效果。</p>
        </div>
      </div>
      <a-alert v-if="error" type="error" show-icon :message="error" class="eval-alert" />
      <div class="eval-panel">
        <div class="eval-panel-title">
          <div>
            <h2>发起评测</h2>
            <p>选择数据集和已发布场景，逐条运行真实会话。</p>
          </div>
          <a-button @click="openEditor()"><Icon name="plus" :size="16" />新建数据集</a-button>
        </div>
        <div class="eval-form">
          <label
            >数据集
            <a-select v-model:value="selectedDataset" :options="datasetOptions" placeholder="选择数据集" />
          </label>
          <label
            >场景
            <a-select
              v-model:value="selectedScenario"
              :options="scenarioOptions"
              placeholder="选择已发布场景"
            />
          </label>
          <label
            >模型
            <a-select
              v-model:value="selectedModel"
              :options="modelOptions"
              allow-clear
              placeholder="使用默认模型"
            />
          </label>
          <a-button
            type="primary"
            :loading="starting"
            :disabled="
              !selectedDataset || !selectedScenario || runs.some((item) => item.status === 'running')
            "
            @click="start"
            >运行评测</a-button
          >
        </div>
        <div v-if="selectedDataset" class="eval-dataset-info">
          {{ datasets.find((item) => item.id === selectedDataset)?.cases.length }} 条案例
          <a-button type="link" @click="openEditor(datasets.find((item) => item.id === selectedDataset))"
            >查看 / 编辑案例</a-button
          >
        </div>
        <p class="eval-note">运行会调用模型并产生费用；需要人工确认或回答的问题将标记为“需人工处理”。</p>
      </div>

      <div class="eval-panel">
        <div class="eval-panel-title">
          <div>
            <h2>评测记录</h2>
            <p>历史批次保留当时的数据集案例与场景版本。</p>
          </div>
          <a-button :loading="loading" @click="refresh()"><Icon name="refresh" :size="16" />刷新</a-button>
        </div>
        <a-empty v-if="!runs.length && !loading" description="还没有评测记录" />
        <div v-else class="eval-runs">
          <button
            v-for="run in runs"
            :key="run.id"
            type="button"
            class="eval-run"
            :class="{ selected: selectedRun?.id === run.id }"
            @click="selectedRun = run"
          >
            <strong>{{ run.datasetName }}</strong>
            <span>{{ run.scenarioName }} · v{{ run.scenarioVersion }}</span>
            <span>{{ label(run.status) }} · {{ run.passed }}/{{ run.total }} 通过</span>
          </button>
        </div>
      </div>

      <div v-if="selectedRun" class="eval-panel" aria-live="polite">
        <div class="eval-panel-title">
          <div>
            <h2>逐条结果</h2>
            <p>
              {{ selectedRun.datasetName }} · {{ selectedRun.scenarioName }} v{{
                selectedRun.scenarioVersion
              }}
              · {{ selectedRun.passed }}/{{ selectedRun.total }} 通过
            </p>
          </div>
        </div>
        <div class="eval-results">
          <details v-for="(item, index) in selectedRun.results" :key="index" class="eval-result">
            <summary>
              <span class="eval-case-title">{{ index + 1 }}. {{ selectedRun.cases[index]?.input }}</span>
              <span :class="'eval-status ' + item.status">{{ label(item.status) }}</span>
            </summary>
            <p v-if="selectedRun.cases[index]?.expectedOutcome">
              <strong>预期：</strong>{{ selectedRun.cases[index].expectedOutcome }}
            </p>
            <p v-if="item.reason"><strong>判断：</strong>{{ item.reason }}</p>
            <p v-if="item.answer" class="eval-answer"><strong>实际回复：</strong>{{ item.answer }}</p>
            <RouterLink v-if="item.sessionId" :to="'/agent/chat/' + item.sessionId" class="text-link"
              >查看完整会话和执行过程</RouterLink
            >
          </details>
        </div>
      </div>
    </div>
    <a-modal
      :open="editing"
      :title="editingId ? '编辑数据集' : '新建数据集'"
      :width="760"
      :confirm-loading="saving"
      ok-text="保存数据集"
      @ok="save"
      @cancel="editing = false"
    >
      <p>每条案例填写任务和预期；也可按行填写必须包含或不得包含的文字。</p>
      <label class="eval-editor-label"
        >数据集名称<a-input v-model:value="name" :maxlength="128" placeholder="例如：需求评审基础案例"
      /></label>
      <div class="eval-case-editor">
        <div v-for="(item, index) in cases" :key="index" class="eval-edit-row">
          <div class="eval-panel-title">
            <strong>案例 {{ index + 1 }}</strong>
            <a-button v-if="cases.length > 1" type="text" danger @click="cases.splice(index, 1)"
              >移除</a-button
            >
          </div>
          <label
            >用户任务<a-textarea
              v-model:value="item.input"
              :rows="2"
              :maxlength="12000"
              placeholder="例如：分析这个需求缺少哪些验收条件"
          /></label>
          <label
            >预期结果（由评判模型判断）<a-textarea
              v-model:value="item.expectedOutcome"
              :rows="2"
              :maxlength="4000"
              placeholder="例如：指出未定义失败回退和权限边界，并给出理由"
          /></label>
          <div class="eval-rule-fields">
            <label>必须包含（每行一项）<a-textarea v-model:value="item.mustContain" :rows="2" /></label>
            <label>不得包含（每行一项）<a-textarea v-model:value="item.mustNotContain" :rows="2" /></label>
          </div>
        </div>
      </div>
      <a-button :disabled="cases.length >= 30" @click="cases.push(newCase())"
        ><Icon name="plus" :size="15" />添加案例</a-button
      >
    </a-modal>
  </main>
</template>

<style scoped>
.eval-page .enterprise-page-inner {
  max-width: 1160px;
}
.eval-alert {
  margin-bottom: 16px;
}
.eval-panel {
  background: var(--surface-card);
  border: 1px solid var(--border-light);
  border-radius: 14px;
  padding: 22px;
  margin-bottom: 18px;
}
.eval-panel-title {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
}
.eval-panel-title h2 {
  margin: 0 0 5px;
  font-size: 17px;
  color: var(--color-text-primary);
}
.eval-panel-title p,
.eval-note {
  margin: 0;
  font-size: 13px;
  color: var(--color-text-secondary);
}
.eval-form {
  display: grid;
  grid-template-columns: 1fr 1fr 1fr auto;
  align-items: end;
  gap: 14px;
  margin-top: 24px;
}
.eval-form label,
.eval-editor-label,
.eval-edit-row label {
  display: grid;
  gap: 8px;
  font-size: 13px;
  color: var(--color-text-primary);
}
.eval-form :deep(.ant-select) {
  width: 100%;
  min-width: 0;
}
.eval-dataset-info {
  display: flex;
  align-items: center;
  gap: 5px;
  margin-top: 14px;
  font-size: 13px;
}
.eval-note {
  margin-top: 14px;
}
.eval-runs {
  display: grid;
  gap: 8px;
  margin-top: 18px;
}
.eval-run {
  display: grid;
  grid-template-columns: 1.5fr 1fr 1fr;
  text-align: left;
  gap: 16px;
  align-items: center;
  width: 100%;
  padding: 14px 16px;
  background: var(--surface-subtle-bg);
  border: 1px solid transparent;
  border-radius: 10px;
  cursor: pointer;
  color: var(--color-text-primary);
}
.eval-run:hover,
.eval-run.selected {
  border-color: var(--color-brand-border);
  background: var(--color-brand-muted);
}
.eval-run span {
  color: var(--color-text-secondary);
  font-size: 13px;
}
.eval-results {
  display: grid;
  gap: 10px;
  margin-top: 20px;
}
.eval-result {
  padding: 14px 16px;
  border-radius: 10px;
  background: var(--surface-subtle-bg);
}
.eval-result summary {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  cursor: pointer;
}
.eval-case-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.eval-result p {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.eval-answer {
  max-height: 260px;
  overflow: auto;
}
.eval-status {
  white-space: nowrap;
  font-size: 13px;
  color: var(--color-text-secondary);
}
.eval-status.passed {
  color: var(--color-success-text);
}
.eval-status.failed,
.eval-status.error {
  color: var(--color-danger-text);
}
.eval-status.blocked {
  color: var(--color-warning-text);
}
.eval-editor-label {
  margin: 18px 0;
}
.eval-case-editor {
  max-height: 55vh;
  overflow-y: auto;
  display: grid;
  gap: 12px;
  margin-bottom: 16px;
}
.eval-edit-row {
  background: var(--surface-subtle-bg);
  padding: 16px;
  border-radius: 10px;
  display: grid;
  gap: 12px;
}
.eval-rule-fields {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}
@media (max-width: 820px) {
  .eval-form {
    grid-template-columns: 1fr 1fr;
  }
  .eval-run {
    grid-template-columns: 1fr;
    gap: 6px;
  }
}
@media (max-width: 560px) {
  .eval-form,
  .eval-rule-fields {
    grid-template-columns: 1fr;
  }
}
</style>
