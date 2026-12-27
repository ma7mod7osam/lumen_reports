<!-- Copyright (c) 2026 Lumen Solutions. All rights reserved.
     SPDX-License-Identifier: LicenseRef-Lumen-Proprietary
     Proprietary and confidential. See license.txt. "Lumen Reports" is a trademark of Lumen Solutions. -->
<template>
  <main class="wrap">
    <div class="top">
      <div>
        <h1>{{ t('Audit trail') }}</h1>
        <p>{{ t('Every recorded change, one row each, across the whole site.') }}</p>
      </div>
      <router-link to="/" class="lbtn">{{ t('Back to dashboards') }}</router-link>
    </div>

    <p v-if="denied" class="err">
      {{ t('You need the Lumen Auditor role to read the audit trail. Ask your administrator.') }}
    </p>

    <template v-else>
      <div class="panel">
        <div class="panel-b filters">
          <div class="lfield req">
            <label>{{ t('From') }}</label>
            <input v-model="form.from_date" type="date" />
          </div>
          <div class="lfield req">
            <label>{{ t('To') }}</label>
            <input v-model="form.to_date" type="date" />
          </div>

          <div v-for="pick in PICKERS" :key="pick.key" class="lfield">
            <label>{{ t(pick.label) }}</label>
            <select v-model="form[pick.key]">
              <option value="">{{ t('Any') }}</option>
              <option v-for="o in (choices[pick.source] || [])" :key="o" :value="o">{{ named(pick.key, o) }}</option>
            </select>
          </div>

          <div v-for="typed in TYPED" :key="typed.key" class="lfield">
            <label>{{ t(typed.label) }}</label>
            <input v-model="form[typed.key]" type="text" :placeholder="t(typed.hint)" />
          </div>
        </div>

        <div class="bar">
          <span v-if="error" class="err inline">{{ error }}</span>
          <span v-else-if="busy" class="note">
            {{ reached ? t('Nothing yet, still looking before {0}...', reached) : t('Reading the history...') }}
          </span>
          <span v-else-if="result" class="note">
            <template v-if="result.total != null">
              {{ t('Changes found') }}: <b class="mono">{{ formatNumber(result.total) }}</b>
            </template>
            <template v-else-if="result.rows.length">{{ range }}</template>
            <template v-else>{{ t('No older changes match.') }}</template>
          </span>
          <span v-else class="note">{{ t('Choose a period, then run it.') }}</span>
          <span style="flex: 1"></span>
          <button class="lbtn" :disabled="busy || exporting || !result" @click="exportCsv">
            {{ exporting ? t('Preparing the file...') : t('Export CSV') }}
          </button>
          <button
            v-if="canPrint"
            class="lbtn"
            :disabled="busy || !result"
            @click="printPdf"
          >
            {{ t('Print PDF') }}
          </button>
          <button v-if="canPrint" class="lbtn" :class="{ on: scheduling }" @click="scheduling = !scheduling">
            {{ t('Schedule') }}
          </button>
          <button class="lbtn primary" :disabled="busy" @click="run">{{ t('Run') }}</button>
        </div>
      </div>

      <div v-if="scheduling" class="panel schedule">
        <div class="panel-b">
          <p class="note lead">{{ t('Sent by email as a PDF, with the filters chosen above. The dates are worked out on the day it is sent.') }}</p>
          <div class="choices">
            <div class="segm">
              <button v-for="p in ['A4', 'Letter']" :key="p" :class="{ on: paper === p }" @click="paper = p">{{ t(p) }}</button>
            </div>
            <div class="segm">
              <button :class="{ on: !arabic }" @click="arabic = false">{{ t('English') }}</button>
              <button :class="{ on: arabic }" @click="arabic = true">{{ t('Arabic') }}</button>
            </div>
          </div>
          <SchedulePanel
            :target="{ report_key: KEY }"
            :paper="paper"
            :arabic="arabic"
            :test-options="{ paper, lang: arabic ? 'ar' : 'en', header: 1 }"
            :filters="undated()"
            :test-filters="sent()"
          />
        </div>
      </div>

      <div v-for="note in (result?.notes || [])" :key="note" class="advice" dir="auto">{{ note }}</div>

      <div v-if="result" class="panel tablewrap" :class="{ waiting: busy }">
        <TableBody :result="shown" />
      </div>
      <div v-if="result && (page > 0 || result.next)" class="pager">
        <button class="lbtn" :disabled="busy || page === 0" @click="turn(page - 1)">{{ t('Newer') }}</button>
        <span class="note">{{ range }}</span>
        <button class="lbtn" :disabled="busy || !result.next" @click="turn(page + 1)">{{ t('Older') }}</button>
      </div>
    </template>
  </main>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { call } from 'frappe-ui'
import SchedulePanel from '@/components/SchedulePanel.vue'
import TableBody from '@/components/widgets/TableBody.vue'
import { downloadFile } from '@/lib/csv'
import { presetRange } from '@/lib/dateRanges'
import { failureOf, readable } from '@/lib/errors'
import { lang, t } from '@/lib/i18n'
import { formatNumber } from '@/lib/palette'
import '@/components/builder/controls.css'

const KEY = 'lumen_reports.audit_trail'
const PAGE = 100

// the pickers are filled from the trail itself, not from the site's lists: an
// auditor often holds no other role, so asking for every User would be refused
const PICKERS = [
  { key: 'company', label: 'Company', source: 'companies' },
  { key: 'module', label: 'Module', source: 'modules' },
  { key: 'doctype', label: 'Document type', source: 'doctypes' },
  { key: 'user', label: 'Changed by', source: 'users' },
  { key: 'action', label: 'Action', source: 'actions' },
  { key: 'status', label: 'Document status', source: 'statuses' },
]

const TYPED = [
  { key: 'document', label: 'Document no.', hint: 'Exact document name' },
  { key: 'field', label: 'Field', hint: 'Part of the field name' },
  { key: 'branch', label: 'Branch', hint: 'Where the document has one' },
  { key: 'cost_center', label: 'Cost centre', hint: 'Where the document has one' },
]

function blank() {
  // local dates. toISOString() is UTC, and anywhere east of it the first of the
  // month began yesterday, so the page opened on the last day of the month before
  const [from_date, to_date] = presetRange('this_month')
  const out = { from_date, to_date }
  for (const p of [...PICKERS, ...TYPED]) out[p.key] = ''
  return out
}

const form = reactive(blank())
const choices = ref({})
const result = ref(null)
const busy = ref(false)
const error = ref('')
const exporting = ref(false)

const scheduling = ref(false)
const paper = ref('A4')
const arabic = ref(lang.value === 'ar')

// What is on screen, as it was asked for. The file, the print and the next page
// all have to answer the question the table answers, and the form may have been
// changed since
const asked = ref({})
// one entry per page already opened: where it starts, and how many rows came
const pages = ref([])
const page = ref(0)
const reached = ref('')
let latest = 0

const range = computed(() => {
  const before = pages.value.slice(0, page.value).reduce((n, p) => n + p.rows, 0)
  const here = result.value?.rows.length || 0
  return here ? t('Changes {0} to {1}', formatNumber(before + 1), formatNumber(before + here)) : ''
})

// "Submitted" is a thing done in one column and a state in the next. English uses
// one word for both and Arabic does not, so each is looked up by what it is
function named(kind, value) {
  const key = `${kind}.${value}`
  const said = t(key)
  return said === key ? value : said
}

const shown = computed(
  () =>
    result.value && {
      ...result.value,
      rows: result.value.rows.map((r) => ({
        ...r,
        action: named('action', r.action),
        document_status: r.document_status && named('status', r.document_status),
      })),
    }
)

// Whether this person holds the role is settled before any request: the server
// writes audit.can_see() into boot as window.lumen_auditor (www/lumen.py), which
// is the same answer that gates the header link. It must never be inferred from
// a failed request. It was, and a real auditor who HELD the role was told to go
// and ask his administrator for it, because what actually failed was an HTTP
// method refused on our side. A request that fails now says what it failed at.
// Only boot, or the server naming a role refusal, closes the page.
// In the Vite dev server boot is unrendered, so anything but an explicit false
// counts as allowed, as capabilities.js does.
const refused = ref(false)
const denied = computed(() => window.lumen_auditor === false || refused.value)

onMounted(async () => {
  try {
    choices.value = await call('lumen_reports.audit.options')
  } catch (e) {
    // the pickers are a convenience, not the page: the dates and the typed
    // filters still run, so say what went wrong and leave the page standing
    error.value = readable(e, t('The filter choices could not be read.'))
  }
})

function sent() {
  const out = {}
  for (const [k, v] of Object.entries(form)) {
    if (v === '' || v === null) continue
    // the report takes these as lists, so one chosen value travels as a list
    out[k] = ['company', 'module', 'doctype', 'user', 'action', 'status'].includes(k) ? [v] : v
  }
  return out
}

function undated() {
  const { from_date, to_date, ...rest } = sent()
  return rest
}

function run() {
  asked.value = sent()
  pages.value = []
  result.value = null
  return turn(0)
}

async function turn(to) {
  const mine = ++latest
  let cursor = to === 0 ? null : pages.value[to]?.cursor || result.value?.next
  error.value = ''
  reached.value = ''
  busy.value = true
  try {
    for (;;) {
      const answer = await call('lumen_reports.integrations.sources.run_report', {
        key: KEY,
        filters: asked.value,
        cursor,
        // the column heads and the notes are written by the server, in the
        // language of the page rather than of the person's Frappe account
        _lang: lang.value,
        page_length: PAGE,
      })
      if (mine !== latest) return // another run was started while this one looked
      if (answer.status !== 'ok') {
        refused.value = answer.status === 'needs_role' || answer.status === 'not_permitted'
        error.value = answer.message ? t(answer.message) : t('That could not be read.')
        return
      }
      const got = answer.result
      // a narrow filter over a long history can use up a whole request without
      // a match. That is not the end of the trail, so go on from where it stopped
      if (!got.rows.length && got.next) {
        cursor = got.next
        reached.value = got.next.slice(0, 10)
        continue
      }
      pages.value = [...pages.value.slice(0, to), { cursor, rows: got.rows.length }]
      page.value = to
      result.value = got
      return
    }
  } catch (e) {
    if (mine === latest) error.value = readable(e, t('That could not be read.'))
  } finally {
    if (mine === latest) busy.value = false
  }
}

// printing needs WeasyPrint, which does not ship with Frappe v14; the rest of
// the page works there, so the button goes rather than failing when pressed
const canPrint = computed(() => window.reports_enabled !== false)

function printPdf() {
  const query = new URLSearchParams({
    key: KEY,
    filters: JSON.stringify(asked.value),
    // a wide report has nowhere to go on a portrait page
    options: JSON.stringify({ paper: 'A4 Landscape', lang: lang.value, header: 1 }),
  })
  window.open(`/api/method/lumen_reports.integrations.sources.download_report?${query}`, '_blank')
}

// written by the server, because the page holds a hundred rows and the file has
// to hold all of them
async function exportCsv() {
  exporting.value = true
  error.value = ''
  const query = new URLSearchParams({ key: KEY, filters: JSON.stringify(asked.value), _lang: lang.value })
  try {
    const response = await fetch(`/api/method/lumen_reports.integrations.sources.download_csv?${query}`, {
      headers: { Accept: 'application/json' },
    })
    if (!response.ok) throw await failureOf(response)
    downloadFile(`audit-trail-${asked.value.from_date}-${asked.value.to_date}.csv`, await response.blob())
  } catch (e) {
    error.value = readable(e, t('The file could not be prepared.'))
  } finally {
    exporting.value = false
  }
}
</script>

<style scoped>
.wrap {
  max-width: 1400px;
  margin: 0 auto;
  padding: 26px 24px 80px;
}
.top {
  display: flex;
  align-items: flex-start;
  gap: 16px;
  margin-bottom: 18px;
}
.top h1 {
  margin: 0;
  font-size: 22px;
  font-weight: 800;
  color: var(--ink);
  letter-spacing: -0.01em;
}
.top p {
  margin: 5px 0 0;
  font-size: 13.5px;
  color: var(--muted);
  font-weight: 500;
}
.top .lbtn {
  margin-inline-start: auto;
  flex: none;
  text-decoration: none;
}

.filters {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: 14px;
}
.lfield.req > label::after {
  content: ' *';
  color: var(--danger);
}
.lfield select {
  height: 36px;
  padding: 0 10px;
  border-radius: 10px;
  border: 1px solid var(--border-2);
  background: var(--panel);
  color: var(--ink);
  font-family: var(--font);
  font-size: 13px;
  width: 100%;
  outline: none;
}

.bar {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 18px 16px;
  border-top: 1px solid var(--border);
}
.note {
  font-size: 12px;
  color: var(--muted);
  font-weight: 600;
}
.err.inline {
  margin: 0;
  font-size: 12px;
}
.advice {
  margin: 12px 0 0;
  padding: 9px 14px;
  border-radius: 10px;
  background: var(--warning-bg);
  color: var(--warning);
  font-size: 12.5px;
  font-weight: 600;
}
.lbtn.on {
  border-color: var(--blue);
  color: var(--blue);
}
.schedule {
  margin-top: 16px;
  max-width: 560px;
}
.schedule .panel-b {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.lead {
  margin: 0;
  line-height: 1.5;
}
.choices {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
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
.pager {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 14px;
  margin-top: 14px;
}
.waiting {
  opacity: 0.55;
}
.tablewrap {
  margin-top: 16px;
  height: 60vh;
  overflow: hidden;
  padding: 0;
}
</style>
