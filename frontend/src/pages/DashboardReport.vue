<!-- Copyright (c) 2026 Lumen Solutions. All rights reserved.
     SPDX-License-Identifier: LicenseRef-Lumen-Proprietary
     Proprietary and confidential. See license.txt. "Lumen Reports" is a trademark of Lumen Solutions. -->
<template>
  <div class="rp">
    <div v-if="!canReport" class="rp-unavailable" dir="auto">
      <p>{{ t('PDF reports need Frappe version 15 or newer.') }}</p>
      <router-link :to="{ name: 'DashboardView', params: { slug } }" class="lbtn">{{ t('Back to the dashboard') }}</router-link>
    </div>
    <div v-if="canReport" class="rbar">
      <router-link :to="{ name: 'DashboardView', params: { slug } }" class="tbtn" :title="t('Back to the dashboard')">
        <svg class="flip-rtl" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="m15 18-6-6 6-6" /></svg>
      </router-link>
      <div class="rtitle" dir="auto">{{ title }}</div>
      <span class="badge b-blue">{{ t('Report') }}</span>
      <span class="grow"></span>
      <a class="lbtn" :href="pdfUrl(true)" target="_blank" rel="noopener">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9V3h12v6" /><rect x="3" y="9" width="18" height="8" rx="2" /><path d="M6 14h12v7H6z" /></svg>
        {{ t('Open to print') }}
      </a>
      <a class="lbtn primary" :href="pdfUrl(false)">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 3v12m0 0 4-4m-4 4-4-4" /><path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" /></svg>
        {{ t('Download PDF') }}
      </a>
    </div>

    <div v-if="canReport" class="rbody">
      <!-- the preview is the PDF itself, so what is shown is exactly what
           gets downloaded, printed or emailed -->
      <div class="rpreview">
        <iframe :key="previewSrc" :src="previewSrc" :title="t('Report preview')" @load="rendering = false"></iframe>
        <div v-if="rendering" class="rloading">
          <span class="spin"></span>
          {{ t('Rendering the PDF…') }}
        </div>
      </div>

      <aside class="rpanel">
        <div class="ptitle">{{ t('Print options') }}</div>

        <div class="grp">
          <div class="eyebrow">{{ t('Paper size') }}</div>
          <div class="segm">
            <button v-for="p in ['A4', 'Letter']" :key="p" :class="{ on: options.paper === p }" @click="options.paper = p">{{ t(p) }}</button>
          </div>
        </div>

        <div class="switches">
          <label class="sw-row">
            <span>{{ t('Company header') }}</span>
            <input v-model="options.header" type="checkbox" class="sw" />
          </label>
          <label class="sw-row">
            <span>{{ t('Page numbers') }}</span>
            <input v-model="options.page_numbers" type="checkbox" class="sw" />
          </label>
          <label class="sw-row" :class="{ off: !aiReady }" :title="aiReady ? '' : t('Needs an AI key in AI settings')">
            <span>
              {{ t('Executive summary') }}
              <small v-if="!aiReady">{{ t('Needs an AI key') }}</small>
            </span>
            <input v-model="options.summary" type="checkbox" class="sw" :disabled="!aiReady" />
          </label>
          <label class="sw-row">
            <span>{{ t('Arabic edition') }}</span>
            <input v-model="arabic" type="checkbox" class="sw" />
          </label>
        </div>

        <p v-if="filtersLabel" class="note">{{ t('Filtered as on the dashboard: {0}', filtersLabel) }}</p>

        <div class="ptitle sep">{{ t('Schedule') }}</div>

        <SchedulePanel
          :target="{ slug: props.slug }"
          :paper="options.paper"
          :arabic="arabic"
          :summary="options.summary"
          :test-options="payload()"
        />
      </aside>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { call } from 'frappe-ui'
import SchedulePanel from '@/components/SchedulePanel.vue'
import { lang, t } from '@/lib/i18n'
import { reportsEnabled } from '@/lib/capabilities'
import '@/components/builder/controls.css'

const props = defineProps({ slug: { type: String, required: true } })
const canReport = reportsEnabled()
const route = useRoute()

const title = ref('')
const filterDefs = ref([])
const aiReady = ref(false)
const filterValues = (() => {
  try {
    return JSON.parse(route.query.filters || '{}') || {}
  } catch {
    return {}
  }
})()

const options = reactive({
  paper: 'A4',
  header: true,
  page_numbers: true,
  summary: false,
})
// the report follows the app's language unless the person switches it here
const arabic = ref(lang.value === 'ar')

// ---- preview ----------------------------------------------------------

const rendering = ref(true)
const previewSrc = ref('')
let previewTimer = null

function payload() {
  return { ...options, lang: arabic.value ? 'ar' : 'en', filter_values: filterValues }
}

function pdfUrl(inline) {
  const params = new URLSearchParams({ slug: props.slug, options: JSON.stringify(payload()) })
  if (inline) params.set('inline', '1')
  return `/api/method/lumen_reports.report.download?${params.toString()}`
}

function refreshPreview() {
  clearTimeout(previewTimer)
  previewTimer = setTimeout(() => {
    rendering.value = true
    previewSrc.value = pdfUrl(true) + `&t=${Date.now()}`
  }, 450)
}

watch([options, arabic], refreshPreview, { deep: true })

const filtersLabel = computed(() => {
  const byName = Object.fromEntries(filterDefs.value.map((f) => [f.name, f.label || f.name]))
  return Object.entries(filterValues)
    .filter(([, v]) => v !== '' && v !== null && v !== undefined)
    .map(([k, v]) => `${t(byName[k] || k)}: ${Array.isArray(v) ? v.join(` ${t('to')} `) : v}`)
    .join(' · ')
})

onMounted(async () => {
  refreshPreview()
  try {
    const d = await call('lumen_reports.api.get_dashboard', { slug: props.slug })
    title.value = d.title
    filterDefs.value = d.filters || []
  } catch {
    /* the preview itself shows the permission error */
  }
  try {
    aiReady.value = !!(await call('lumen_reports.ai.get_ai_status'))?.configured
  } catch {
    aiReady.value = false
  }
})
</script>

<style scoped>
.rp {
  min-height: calc(100vh - 64px);
  display: flex;
  flex-direction: column;
}
.rbar {
  position: sticky;
  top: 64px;
  z-index: 30;
  display: flex;
  align-items: center;
  gap: 10px;
  height: 56px;
  padding: 0 16px;
  background: color-mix(in srgb, var(--bg) 88%, transparent);
  backdrop-filter: saturate(160%) blur(12px);
  border-bottom: 1px solid var(--border);
}
.tbtn {
  width: 32px;
  height: 32px;
  border-radius: 9px;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--muted);
}
.tbtn:hover {
  background: var(--panel-2);
  color: var(--ink);
}
.rtitle {
  font-size: 15px;
  font-weight: 800;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 40vw;
}
.grow {
  flex: 1;
}
.lbtn {
  text-decoration: none;
}

.rbody {
  flex: 1;
  display: flex;
  min-height: 0;
}
.rpreview {
  flex: 1;
  min-width: 0;
  position: relative;
  background: var(--panel-3);
}
.rpreview iframe {
  width: 100%;
  height: calc(100vh - 120px);
  border: 0;
  display: block;
}
.rloading {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  background: color-mix(in srgb, var(--panel-3) 70%, transparent);
  color: var(--ink-2);
  font-size: 13px;
  font-weight: 600;
}
.spin {
  width: 16px;
  height: 16px;
  border-radius: 50%;
  border: 2px solid var(--border-2);
  border-top-color: var(--blue);
  animation: spin 0.8s linear infinite;
}
@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

.rpanel {
  width: 320px;
  flex: none;
  height: calc(100vh - 120px);
  overflow-y: auto;
  padding: 16px;
  background: var(--panel);
  border-inline-start: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.ptitle {
  font-size: 14px;
  font-weight: 800;
  color: var(--ink);
}
.ptitle.sep {
  border-top: 1px solid var(--border);
  padding-top: 14px;
  margin-top: 4px;
}
.grp {
  display: flex;
  flex-direction: column;
  gap: 7px;
}
.eyebrow {
  font-family: var(--mono);
  font-size: 9.5px;
  letter-spacing: 0.09em;
  text-transform: uppercase;
  color: var(--faint);
  font-weight: 600;
}
.segm {
  display: flex;
  background: var(--panel-2);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 3px;
  gap: 2px;
}
.segm button {
  flex: 1;
  height: 28px;
  border: none;
  background: transparent;
  border-radius: 7px;
  font-family: var(--font);
  font-size: 12px;
  font-weight: 700;
  color: var(--muted);
  cursor: pointer;
}
.segm button.on {
  background: var(--panel);
  color: var(--ink);
  box-shadow: var(--shadow);
}
.switches {
  display: flex;
  flex-direction: column;
  border-top: 1px solid var(--border);
  padding-top: 4px;
}
.sw-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 7px 0;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink-2);
  cursor: pointer;
}
.sw-row small {
  display: block;
  font-size: 10.5px;
  font-weight: 500;
  color: var(--faint);
}
.sw-row.off {
  cursor: default;
}
/* a switch drawn from a plain checkbox, so it stays keyboard-accessible */
.sw {
  appearance: none;
  width: 32px;
  height: 18px;
  flex: none;
  border-radius: 99px;
  background: var(--border-2);
  position: relative;
  cursor: pointer;
  transition: background 0.15s;
}
.sw::after {
  content: '';
  position: absolute;
  top: 2px;
  inset-inline-start: 2px;
  width: 14px;
  height: 14px;
  border-radius: 50%;
  background: #fff;
  transition: inset-inline-start 0.15s;
}
.sw:checked {
  background: var(--blue);
}
.sw:checked::after {
  inset-inline-start: 16px;
}
.sw:disabled {
  opacity: 0.45;
  cursor: default;
}
.note {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--muted);
}
@media (max-width: 900px) {
  .rbody {
    flex-direction: column;
  }
  .rpanel {
    width: auto;
    height: auto;
    border-inline-start: none;
    border-top: 1px solid var(--border);
  }
  .rpreview iframe {
    height: 70vh;
  }
}
</style>
