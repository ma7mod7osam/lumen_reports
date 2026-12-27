<!-- Copyright (c) 2026 Lumen Solutions. All rights reserved.
     SPDX-License-Identifier: LicenseRef-Lumen-Proprietary
     Proprietary and confidential. See license.txt. "Lumen Reports" is a trademark of Lumen Solutions. -->
<template>
  <div class="sp">
    <div v-if="!sched.loaded" class="skel" style="height: 60px; border-radius: 10px"></div>

    <template v-else>
      <div class="info">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 3" /></svg>
        <span>
          {{ t('Each recipient gets their own copy, rendered with their own permissions.') }}
          <template v-if="isReport">{{ t('Anyone who cannot open this report is skipped.') }}</template>
        </span>
      </div>

      <div v-if="!sched.email_ready" class="warn">
        {{ t('This site has no outgoing email account yet. Schedules can be saved, but nothing is sent until one is set up in the desk under Email Account.') }}
      </div>

      <div v-for="s in sched.schedules" :key="s.name" class="srow" :class="{ disabled: !s.enabled }">
        <div class="srow-main">
          <div class="srow-t">{{ describe(s) }}</div>
          <div v-if="s.report_period" class="srow-s">{{ t('Covers: {0}', t(s.report_period)) }}</div>
          <div v-if="filterText(s.report_filters)" class="srow-s" dir="auto">{{ filterText(s.report_filters) }}</div>
          <div class="srow-s">
            {{ t('Recipients: {0}', s.recipients.length) }} · {{ t(s.language) }} · {{ t(s.paper) }}
          </div>
          <div v-if="s.enabled && s.next_run" class="srow-s">{{ t('Next: {0}', when(s.next_run)) }}</div>
          <div v-if="s.last_status" class="srow-s muted" dir="auto">{{ t('Last run: {0}', s.last_status) }}</div>
        </div>
        <div v-if="s.can_edit" class="srow-acts">
          <input type="checkbox" class="sw" :checked="!!s.enabled" :title="t('Enabled')" @change="toggle(s, $event.target.checked)" />
          <button class="icon-btn" :title="t('Delete')" @click="remove(s)">
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M3 6h18M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2m3 0v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6" /></svg>
          </button>
        </div>
      </div>

      <p v-if="!sched.can_schedule && isReport" class="note">
        {{ t('Adding a schedule needs the Lumen Builder or Lumen Manager role as well.') }}
      </p>
      <template v-if="sched.can_schedule">
        <button v-if="!draft" class="lbtn sm add" @click="startDraft">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M12 5v14M5 12h14" /></svg>
          {{ t('New schedule') }}
        </button>

        <div v-else class="draft">
          <div class="segm">
            <button v-for="f in ['Daily', 'Weekly', 'Monthly']" :key="f" :class="{ on: draft.frequency === f }" @click="draft.frequency = f">{{ t(f) }}</button>
          </div>
          <div class="drow">
            <select v-if="draft.frequency === 'Weekly'" v-model="draft.day_of_week" class="ctl">
              <option v-for="d in WEEKDAYS" :key="d" :value="d">{{ t(d) }}</option>
            </select>
            <select v-else-if="draft.frequency === 'Monthly'" v-model.number="draft.day_of_month" class="ctl">
              <option v-for="d in 28" :key="d" :value="d">{{ t('Day {0}', d) }}</option>
            </select>
            <input v-model="draft.send_time" type="time" class="ctl time" />
          </div>
          <template v-if="isReport">
            <div class="eyebrow">{{ t('Period covered') }}</div>
            <select v-model="draft.report_period" class="ctl">
              <option v-for="p in PERIODS" :key="p" :value="p">{{ t(p) }}</option>
            </select>
          </template>
          <div class="eyebrow">{{ t('Recipients') }}</div>
          <div class="chips">
            <span v-for="u in draft.recipients" :key="u" class="pchip">
              {{ userName(u) }}
              <button :title="t('Remove')" @click="draft.recipients = draft.recipients.filter((x) => x !== u)">
                <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"><path d="M6 6l12 12M18 6 6 18" /></svg>
              </button>
            </span>
          </div>
          <select class="ctl" :value="''" @change="addRecipient">
            <option value="" disabled>{{ t('Add person…') }}</option>
            <option v-for="u in availableUsers" :key="u.name" :value="u.name">{{ u.full_name || u.name }}</option>
          </select>
          <p v-if="isReport" class="note" dir="auto">
            {{ filterText(props.filters) ? t('Filters: {0}', filterText(props.filters)) : t('No filters, so everything in that period.') }}
          </p>
          <p class="note">
            {{
              props.summary
                ? t('Sent with the options above: {0}, {1}, with the executive summary.', t(props.paper), props.arabic ? t('Arabic') : t('English'))
                : t('Sent with the options above: {0}, {1}.', t(props.paper), props.arabic ? t('Arabic') : t('English'))
            }}
          </p>
          <div class="dacts">
            <button class="lbtn sm primary" :disabled="!draft.recipients.length || saving" @click="saveDraft">{{ t('Save schedule') }}</button>
            <button class="lbtn sm" @click="draft = null">{{ t('Cancel') }}</button>
          </div>
        </div>
      </template>

      <button class="lbtn sm test" :disabled="testing" @click="sendTest">
        {{ testing ? t('Sending…') : t('Send me a test now') }}
      </button>
      <p v-if="message" class="note" :class="{ bad: messageBad }" dir="auto">{{ message }}</p>
    </template>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { call } from 'frappe-ui'
import { readable } from '@/lib/errors'
import { t } from '@/lib/i18n'
import '@/components/builder/controls.css'

// the schedules of one dashboard, or of one report an app registered. The two
// differ only in what they are attached to and, for a report, in the period and
// the filters each run is worked out from
const props = defineProps({
  target: { type: Object, required: true }, // { slug } or { report_key }
  paper: { type: String, default: 'A4' },
  arabic: { type: Boolean, default: false },
  summary: { type: Boolean, default: false },
  testOptions: { type: Object, default: () => ({}) },
  filters: { type: Object, default: () => ({}) }, // a report's filters, without its dates
  testFilters: { type: Object, default: () => ({}) }, // and with them, for a copy sent now
})

const WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
const PERIODS = ['Yesterday', 'Previous 7 Days', 'Last Month', 'This Month']
const PERIOD_FOR = { Daily: 'Yesterday', Weekly: 'Previous 7 Days', Monthly: 'Last Month' }

const isReport = computed(() => !!props.target.report_key)

const sched = reactive({ loaded: false, schedules: [], can_schedule: false, email_ready: true })
const users = ref([])
const draft = ref(null)
const saving = ref(false)
const testing = ref(false)
const message = ref('')
const messageBad = ref(false)

const availableUsers = computed(() => users.value.filter((u) => !draft.value?.recipients.includes(u.name)))

function userName(id) {
  const u = users.value.find((x) => x.name === id)
  return u?.full_name || id
}

async function loadSchedules() {
  try {
    Object.assign(sched, await call('lumen_reports.schedules.get_schedules', props.target), { loaded: true })
  } catch {
    sched.loaded = true
  }
  if (sched.can_schedule && !users.value.length) {
    try {
      users.value = isReport.value
        ? await call('lumen_reports.schedules.get_report_readers', props.target)
        : await call('lumen_reports.api.get_assignable_users')
    } catch {
      users.value = []
    }
  }
}

function startDraft() {
  draft.value = {
    frequency: 'Weekly',
    day_of_week: 'Monday',
    day_of_month: 1,
    send_time: '08:00',
    recipients: [],
    ...(isReport.value ? { report_period: 'Previous 7 Days' } : {}),
  }
}

function addRecipient(event) {
  const id = event.target.value
  if (id && !draft.value.recipients.includes(id)) draft.value.recipients.push(id)
  event.target.value = ''
}

async function saveDraft() {
  saving.value = true
  message.value = ''
  try {
    await call('lumen_reports.schedules.save_schedule', {
      payload: {
        ...props.target,
        ...(isReport.value ? { report_filters: props.filters } : {}),
        ...draft.value,
        send_time: `${draft.value.send_time}:00`.slice(0, 8),
        language: props.arabic ? 'Arabic' : 'English',
        paper: props.paper,
        include_summary: props.summary ? 1 : 0,
      },
    })
    draft.value = null
    await loadSchedules()
  } catch (e) {
    showError(e)
  } finally {
    saving.value = false
  }
}

async function toggle(s, enabled) {
  try {
    await call('lumen_reports.schedules.save_schedule', { payload: { name: s.name, enabled: enabled ? 1 : 0 } })
    await loadSchedules()
  } catch (e) {
    showError(e)
  }
}

async function remove(s) {
  if (!window.confirm(t('Delete this schedule? Nobody on it will receive the report any more.'))) return
  try {
    await call('lumen_reports.schedules.delete_schedule', { name: s.name })
    await loadSchedules()
  } catch (e) {
    showError(e)
  }
}

async function sendTest() {
  testing.value = true
  message.value = ''
  try {
    const r = await call('lumen_reports.schedules.send_test', {
      ...props.target,
      options: props.testOptions,
      ...(isReport.value ? { filters: props.testFilters } : {}),
    })
    messageBad.value = false
    message.value = t('Sent to {0}. It may take a minute to arrive.', r.sent_to)
  } catch (e) {
    showError(e)
  } finally {
    testing.value = false
  }
}

function showError(e) {
  messageBad.value = true
  message.value = readable(e, t('That could not be saved.'))
}

function describe(s) {
  const time = s.send_time || '08:00'
  if (s.frequency === 'Daily') return t('Every day at {0}', time)
  if (s.frequency === 'Monthly') return t('On day {0} of every month at {1}', s.day_of_month, time)
  return t('Every {0} at {1}', t(s.day_of_week), time)
}

function when(value) {
  const d = new Date(String(value).replace(' ', 'T'))
  if (Number.isNaN(d.getTime())) return value
  const day = t(WEEKDAYS[(d.getDay() + 6) % 7])
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  return `${day} ${d.getDate()}/${d.getMonth() + 1} ${hh}:${mm}`
}

// a daily report of the last week repeats itself six times over, so the period
// follows the cadence until someone chooses otherwise
watch(
  () => draft.value?.frequency,
  (frequency) => {
    if (frequency && isReport.value) draft.value.report_period = PERIOD_FOR[frequency]
  }
)

function filterText(filters) {
  return Object.values(filters || {})
    .map((v) => (Array.isArray(v) ? v.join(', ') : v))
    .filter((v) => v !== '' && v !== null && v !== undefined)
    .map((v) => t(String(v)))
    .join(' · ')
}

onMounted(loadSchedules)
</script>

<style scoped>
.sp {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.eyebrow {
  font-family: var(--mono);
  font-size: 9.5px;
  letter-spacing: 0.09em;
  text-transform: uppercase;
  color: var(--faint);
  font-weight: 600;
}
.note {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--muted);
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
.note.bad {
  color: var(--danger);
}
.info,
.warn {
  display: flex;
  gap: 8px;
  padding: 9px 11px;
  border-radius: 10px;
  font-size: 11.5px;
  line-height: 1.5;
  font-weight: 600;
}
.info {
  background: var(--success-bg);
  color: var(--success);
}
.info svg {
  flex: none;
  margin-top: 2px;
}
.warn {
  background: var(--warning-bg);
  color: var(--warning);
}
.srow {
  display: flex;
  gap: 8px;
  padding: 10px 11px;
  border: 1px solid var(--border);
  border-radius: 11px;
}
.srow.disabled {
  opacity: 0.6;
}
.srow-main {
  flex: 1;
  min-width: 0;
}
.srow-t {
  font-size: 12.5px;
  font-weight: 700;
  color: var(--ink);
}
.srow-s {
  font-size: 11px;
  color: var(--muted);
  margin-top: 2px;
}
.srow-s.muted {
  color: var(--faint);
}
.srow-acts {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
}
.icon-btn {
  width: 26px;
  height: 26px;
  border-radius: 7px;
  border: 1px solid var(--border-2);
  background: var(--panel);
  color: var(--muted);
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
}
.icon-btn:hover {
  color: var(--danger);
  border-color: var(--danger);
}
.add,
.test {
  justify-content: center;
}
.draft {
  display: flex;
  flex-direction: column;
  gap: 9px;
  padding: 11px;
  border: 1px dashed var(--border-2);
  border-radius: 11px;
}
.drow {
  display: flex;
  gap: 7px;
}
.ctl {
  height: 34px;
  padding: 0 10px;
  border-radius: 9px;
  border: 1px solid var(--border-2);
  background: var(--panel);
  color: var(--ink);
  font-family: var(--font);
  font-size: 12.5px;
  flex: 1;
  min-width: 0;
}
.ctl.time {
  flex: none;
  width: 104px;
  font-family: var(--mono);
}
.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.pchip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding-block: 4px;
  padding-inline: 10px 6px;
  border-radius: 99px;
  background: var(--panel-2);
  font-size: 11.5px;
  font-weight: 600;
  color: var(--ink-2);
}
.pchip button {
  width: 16px;
  height: 16px;
  border: none;
  background: none;
  color: var(--muted);
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 0;
}
.dacts {
  display: flex;
  gap: 7px;
}
</style>
