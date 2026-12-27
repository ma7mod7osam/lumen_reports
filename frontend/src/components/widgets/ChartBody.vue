<!-- Copyright (c) 2026 Lumen Solutions. All rights reserved.
     SPDX-License-Identifier: LicenseRef-Lumen-Proprietary
     Proprietary and confidential. See license.txt. "Lumen Reports" is a trademark of Lumen Solutions. -->
<template>
  <!-- not every "chart" is an ECharts canvas: the tree and the progress bars are
       plain DOM, handled here so every call site keeps passing one component -->
  <TreeBody v-if="widgetType === 'Tree Report'" :result="result" />

  <div v-else-if="widgetType === 'Progress Bars'" class="pbars">
    <div v-for="row in progressRows" :key="row.label" class="pbar">
      <div class="pbar-h">
        <span class="pbar-l">{{ row.label }}</span>
        <b class="mono pbar-v">{{ row.pct }}%</b>
      </div>
      <div class="prog"><i :style="{ width: Math.min(row.pct, 100) + '%', background: row.color }"></i></div>
      <div v-if="row.caption" class="pbar-c mono">{{ row.caption }}</div>
    </div>
    <div v-if="!progressRows.length" class="pbar-empty">{{ t('Nothing to show yet') }}</div>
  </div>

  <!-- a chart of nothing is a white card, which reads as one that failed -->
  <div v-else class="relative h-full w-full" style="min-height: 120px">
    <!-- The chart mirrors itself for Arabic, in localize(). Left to inherit the
         page's direction as well, SVG text would turn a second time: "start"
         becomes the right edge, and labels land on top of their own markers. An
         Arabic word is still written right to left, that is the letters' doing. -->
    <div ref="chartEl" dir="ltr" class="h-full w-full" :style="{ minHeight: '120px', visibility: bare ? 'hidden' : '' }"></div>
    <div v-if="bare" class="bare">{{ t('Nothing to show yet') }}</div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts'
import { formatNumber, formatValue } from '@/lib/palette'
import { cssv, chartPalette, themeVersion } from '@/lib/theme'
import { axisLabel, isRtl, t } from '@/lib/i18n'
import { MONO, SANS } from '@/lib/fonts'
import TreeBody from '@/components/widgets/TreeBody.vue'

const props = defineProps({
  widgetType: { type: String, required: true },
  result: { type: Object, default: null },
  selectable: { type: Boolean, default: false },
  // the widget's query — used to detect time series (never folded)
  query: { type: Object, default: null },
  // palette slot for single-series charts (user-chosen accent color)
  accent: { type: Number, default: 0 },
  // gauge only: the target the value is measured against
  target: { type: [Number, String], default: null },
})

const bare = computed(
  () =>
    !!props.result &&
    props.result.result_type !== 'number' &&
    !Object.values(props.result).some((v) => Array.isArray(v) && v.length)
)

const WEEKDAY_ORDER = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']

function sortWeekdays(labels) {
  // engine returns labels alphabetically; put weekdays in calendar order
  if (labels.length && labels.every((l) => WEEKDAY_ORDER.includes(l))) {
    return [...labels].sort((a, b) => WEEKDAY_ORDER.indexOf(a) - WEEKDAY_ORDER.indexOf(b))
  }
  return labels
}
const emit = defineEmits(['select'])

// ---- high-cardinality handling ------------------------------------------
// beyond a handful of identities a pie is unreadable and a bar axis is a
// picket fence: fold the tail into a muted, non-interactive "Other" bucket
const MAX_SLICES = 8 // pie/donut: 7 + Other
const MAX_BARS = 20 // bar: 19 + Other
const MAX_RADAR_AXES = 10 // a radar web past this is unreadable
const MAX_RADAR_SERIES = 4 // overlapping webs muddy each other
const MAX_RINGS = 5 // concentric rings run out of radius fast
const MAX_SERIES = 6 // grouped/stacked bars and multi-line legends
const MULTI_TYPES = ['Bar Chart', 'Stacked Bar', 'Line Chart', 'Area Chart']

// ---- progress bars (plain DOM, not ECharts) ------------------------------
const progressRows = computed(() => {
  const labels = props.result?.labels || []
  const values = props.result?.values || []
  const target = Number(props.target) || 0
  const max = Math.max(...values.map((v) => Number(v) || 0), 1)
  const fmt = (v) =>
    props.result?.format ? formatValue(v, props.result.format) : formatNumber(v, { compact: v >= 100000 })
  return labels.slice(0, 8).map((label, i) => {
    const value = Number(values[i]) || 0
    // against a target it's progress; without one, share of the largest bar
    const pct = Math.round((target ? value / target : value / max) * 100)
    return {
      label: axisLabel(label, props.query?.group_by?.time_grain),
      pct,
      // running hot reads as a warning even when the bar is "full"
      color: pct >= 95 ? cssv('--danger') : pct >= 85 ? cssv('--warning') : accentColor(),
      caption: target ? t('{0} of {1}', fmt(value), fmt(target)) : fmt(value),
    }
  })
})

function accentColor() {
  const palette = chartPalette()
  return palette[(props.accent || 0) % palette.length]
}

function prettyLabel(text) {
  if (!text) return ''
  return String(text)
    .replace(/_/g, ' ')
    .replace(/^\w/, (c) => c.toUpperCase())
}

/** rank -> cap -> restore the engine's ordering (weekdays in calendar order) */
function topPairs(labels, values, max) {
  let pairs = labels.map((label, i) => [label, Number(values[i]) || 0])
  if (pairs.length > max) {
    const keep = new Set(
      [...pairs]
        .sort((a, b) => b[1] - a[1])
        .slice(0, max)
        .map((p) => p[0])
    )
    pairs = pairs.filter((p) => keep.has(p[0]))
  }
  if (pairs.length && pairs.every((p) => WEEKDAY_ORDER.includes(p[0]))) {
    pairs.sort((a, b) => WEEKDAY_ORDER.indexOf(a[0]) - WEEKDAY_ORDER.indexOf(b[0]))
  }
  return pairs
}

// every "Other" bucket this chart has drawn, in whichever language it was
// drawn in, so a click on one is never taken as a real value
const otherNames = new Set()

function otherLabel(count) {
  const name = t('Other ({0} more)', count)
  otherNames.add(name)
  return name
}

function isOther(name) {
  return typeof name === 'string' && otherNames.has(name)
}

function isTimeSeries() {
  return !!props.query?.group_by?.time_grain
}

function foldSeries(result, maxItems) {
  const labels = result.labels || []
  const values = result.values || []
  if (labels.length <= maxItems) return { labels, values }
  // rank by value; keep the engine's original order for the survivors
  const ranked = labels
    .map((label, i) => ({ value: Number(values[i]) || 0, i }))
    .sort((a, b) => b.value - a.value)
  const keep = new Set(ranked.slice(0, maxItems - 1).map((r) => r.i))
  const outLabels = []
  const outValues = []
  let rest = 0
  let restCount = 0
  labels.forEach((label, i) => {
    if (keep.has(i)) {
      outLabels.push(label)
      outValues.push(values[i])
    } else {
      rest += Number(values[i]) || 0
      restCount++
    }
  })
  outLabels.push(otherLabel(restCount))
  outValues.push(rest)
  return { labels: outLabels, values: outValues }
}

defineExpose({
  getDataURL: () => chart?.getDataURL({ pixelRatio: 2, backgroundColor: cssv('--panel') }),
})

const chartEl = ref(null)
let chart = null
let resizeObserver = null

onMounted(() => {
  ensureChart()
  if (props.result) render()
})

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  chart?.dispose()
  chart = null
})

watch(
  () => [props.result, props.widgetType, props.accent],
  () => props.result && render()
)
watch(themeVersion, () => props.result && chart && render())

function ensureChart() {
  if (chart || !chartEl.value) return
  chart = echarts.init(chartEl.value, null, { renderer: 'svg' })
  resizeObserver = new ResizeObserver(() => chart?.resize())
  resizeObserver.observe(chartEl.value)
  chart.on('click', (params) => {
    // the synthetic "Other" bucket is not a real dimension value — never cross-filter on it
    if (props.selectable && params.name && !isOther(params.name)) {
      emit('select', { label: params.name })
    }
  })
  // debug/test handle
  chartEl.value.__lumen_chart = chart
}

function axisChrome() {
  return {
    axisLine: { show: false },
    axisTick: { show: false },
    axisLabel: {
      color: cssv('--faint'),
      fontSize: 10,
      fontFamily: MONO,
    },
  }
}

function tooltipChrome(trigger) {
  return {
    trigger,
    backgroundColor: cssv('--ink'),
    borderWidth: 0,
    padding: [6, 10],
    textStyle: { color: cssv('--bg'), fontSize: 12, fontFamily: SANS },
    extraCssText: 'border-radius:8px;box-shadow:' + cssv('--shadow-md') + ';',
    valueFormatter: (v) =>
      props.result?.format ? formatValue(v, props.result.format) : formatNumber(v),
  }
}

function baseCartesian(labels) {
  return {
    grid: { left: 6, right: 8, top: 14, bottom: 4, containLabel: true },
    tooltip: tooltipChrome('axis'),
    xAxis: { type: 'category', data: labels, boundaryGap: true, ...axisChrome() },
    yAxis: {
      type: 'value',
      splitNumber: 4,
      splitLine: { lineStyle: { color: cssv('--grid-line'), width: 1 } },
      axisLabel: {
        color: cssv('--faint'),
        fontSize: 10,
        fontFamily: MONO,
        formatter: (v) => formatNumber(v, { compact: true }),
      },
    },
  }
}

function buildOption() {
  const type = props.widgetType
  const palette = chartPalette()
  // single-series charts wear the user-chosen accent (palette slot)
  const c1 = palette[(props.accent || 0) % palette.length]

  if (type === 'Heatmap') return buildHeatmap(palette)
  if (type === 'Gauge') return buildGauge(palette)
  if (type === 'Scatter') return buildScatter(palette)
  if (type === 'Radar') return buildRadar(palette)
  if (type === 'Rings') return buildRings(palette)
  // a second grouping turns the cartesian charts into grouped/stacked/multi-line
  if (props.result?.result_type === 'matrix' && MULTI_TYPES.includes(type)) {
    return buildMultiSeries(palette, type)
  }

  // fold long categorical tails into "Other"; never fold a time axis
  let { labels = [], values = [] } = props.result || {}
  if (type === 'Pie Chart' || type === 'Donut Chart' || type === 'Funnel') {
    ;({ labels, values } = foldSeries({ labels, values }, MAX_SLICES))
  } else if ((type === 'Bar Chart' || type === 'Horizontal Bar') && !isTimeSeries()) {
    ;({ labels, values } = foldSeries({ labels, values }, MAX_BARS))
  }
  // weekday series in calendar order (fold keeps pairs aligned via re-zip)
  if (labels.length && labels.every((l) => WEEKDAY_ORDER.includes(l))) {
    const zipped = labels.map((l, i) => [l, values[i]])
    zipped.sort((a, b) => WEEKDAY_ORDER.indexOf(a[0]) - WEEKDAY_ORDER.indexOf(b[0]))
    labels = zipped.map((z) => z[0])
    values = zipped.map((z) => z[1])
  }

  if (type === 'Waterfall') {
    // each value is a delta; bars float on an invisible running-balance stack
    const inflow = palette[1 % palette.length]
    const outflow = cssv('--danger')
    const bases = []
    const spans = []
    const colors = []
    let running = 0
    values.forEach((v) => {
      const n = Number(v) || 0
      bases.push(n >= 0 ? running : running + n)
      spans.push(Math.abs(n))
      colors.push(n >= 0 ? inflow : outflow)
      running += n
    })
    // closing balance
    const cats = [...labels, t('Total')]
    bases.push(0)
    spans.push(Math.abs(running))
    colors.push(c1)

    const deltaAt = (i) => (i < values.length ? Number(values[i]) || 0 : running)
    const option = baseCartesian(cats)
    if (cats.length > 10) {
      option.xAxis.axisLabel = { ...option.xAxis.axisLabel, rotate: 42, fontSize: 9, hideOverlap: true }
      option.grid.bottom = 8
    }
    return {
      ...option,
      tooltip: {
        ...tooltipChrome('axis'),
        formatter: (entries) => {
          const i = entries[0].dataIndex
          const raw = deltaAt(i)
          const sign = i < values.length && raw > 0 ? '+' : ''
          // the axis value is the relabelled one (Jan 2026), not the raw key
          return `<b>${entries[0].axisValue ?? cats[i]}</b> ${sign}${formatNumber(raw)}`
        },
      },
      series: [
        {
          type: 'bar',
          stack: 'wf',
          data: bases,
          itemStyle: { color: 'transparent' },
          emphasis: { itemStyle: { color: 'transparent' } },
          silent: true,
        },
        {
          type: 'bar',
          stack: 'wf',
          data: spans.map((value, i) => ({
            value,
            itemStyle: { color: colors[i], borderRadius: 4 },
          })),
          barMaxWidth: 34,
          label: {
            show: true,
            position: 'top',
            color: cssv('--faint'),
            fontSize: 9.5,
            fontFamily: MONO,
            formatter: ({ dataIndex }) => {
              const raw = deltaAt(dataIndex)
              const sign = dataIndex < values.length && raw > 0 ? '+' : ''
              return sign + formatNumber(raw, { compact: true })
            },
          },
        },
      ],
    }
  }

  if (type === 'Sparkline') {
    const nums = values.map((v) => Number(v) || 0)
    const last = nums.length ? nums[nums.length - 1] : 0
    const first = nums.length ? nums[0] : 0
    const change = first ? ((last - first) / Math.abs(first)) * 100 : 0
    const up = change >= 0
    return {
      grid: { left: 0, right: 0, top: '54%', bottom: 0 },
      tooltip: { ...tooltipChrome('axis'), axisPointer: { type: 'line' } },
      xAxis: { type: 'category', data: labels, show: false, boundaryGap: false },
      yAxis: { type: 'value', show: false, min: 'dataMin', max: 'dataMax' },
      series: [
        {
          type: 'line',
          data: nums,
          smooth: 0.4,
          showSymbol: false,
          lineStyle: { width: 2.4, color: c1, cap: 'round' },
          areaStyle: {
            color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
              { offset: 0, color: echarts.color.modifyAlpha(c1, 0.3) },
              { offset: 1, color: echarts.color.modifyAlpha(c1, 0) },
            ]),
          },
        },
      ],
      graphic: [
        {
          type: 'text',
          left: 1,
          top: 2,
          style: {
            text: props.result?.format ? formatValue(last, props.result.format) : formatNumber(last),
            fill: cssv('--ink'),
            fontSize: 26,
            fontWeight: 800,
            fontFamily: SANS,
          },
        },
        {
          type: 'text',
          left: 2,
          top: 34,
          style: {
            text: `${up ? '▲' : '▼'} ${Math.abs(change).toFixed(1)}%${
              labels.length ? ' ' + t('since {0}', axisLabel(labels[0], props.query?.group_by?.time_grain)) : ''
            }`,
            fill: up ? cssv('--success') : cssv('--danger'),
            fontSize: 11.5,
            fontWeight: 700,
            fontFamily: SANS,
          },
        },
      ],
    }
  }

  if (type === 'Horizontal Bar') {
    const muted = cssv('--baseline')
    // largest at the top
    const rev = labels.map((l, i) => [l, values[i]]).reverse()
    return {
      grid: { left: 8, right: 44, top: 6, bottom: 4, containLabel: true },
      tooltip: tooltipChrome('axis'),
      xAxis: {
        type: 'value',
        splitLine: { lineStyle: { color: cssv('--grid-line'), width: 1 } },
        axisLabel: {
          color: cssv('--faint'),
          fontSize: 9,
          fontFamily: MONO,
          formatter: (v) => formatNumber(v, { compact: true }),
        },
      },
      yAxis: {
        type: 'category',
        data: rev.map((z) => z[0]),
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: {
          color: cssv('--ink-2'),
          fontSize: 11,
          fontWeight: 600,
          fontFamily: SANS,
          width: 110,
          overflow: 'truncate',
        },
      },
      series: [
        {
          type: 'bar',
          // a ranked list reads better with one colour per row (kit style),
          // but a long tail would exhaust the palette — stay single-colour then
          data: rev.map(([label, value], i) => ({
            value,
            itemStyle: {
              color: isOther(label)
                ? muted
                : rev.length <= palette.length
                  ? palette[(rev.length - 1 - i) % palette.length]
                  : c1,
              borderRadius: [0, 5, 5, 0],
            },
          })),
          barMaxWidth: 18,
          cursor: props.selectable ? 'pointer' : 'default',
          label: {
            show: true,
            position: 'right',
            color: cssv('--ink-2'),
            fontSize: 10.5,
            fontWeight: 700,
            fontFamily: MONO,
            formatter: ({ value }) => formatNumber(value, { compact: true }),
          },
        },
      ],
    }
  }

  if (type === 'Funnel') {
    return {
      tooltip: { ...tooltipChrome('item') },
      series: [
        {
          type: 'funnel',
          sort: 'descending',
          gap: 4,
          top: 8,
          bottom: 8,
          left: '6%',
          width: '88%',
          data: labels.map((label, i) => ({
            name: label,
            value: values[i],
            itemStyle: {
              color: isOther(label)
                ? cssv('--baseline')
                : echarts.color.modifyAlpha(palette[i % palette.length], Math.max(1 - i * 0.09, 0.55)),
              borderWidth: 0,
            },
          })),
          label: {
            show: true,
            position: 'inside',
            color: '#fff',
            fontWeight: 700,
            fontSize: 11.5,
            fontFamily: SANS,
          },
          emphasis: { label: { fontSize: 12 } },
          cursor: props.selectable ? 'pointer' : 'default',
        },
      ],
    }
  }

  if (type === 'Bar Chart') {
    const option = baseCartesian(labels)
    // crowded categorical axes get slanted, smaller labels
    if (labels.length > 10) {
      option.xAxis.axisLabel = {
        ...option.xAxis.axisLabel,
        rotate: 42,
        fontSize: 9,
        interval: 0,
        hideOverlap: true,
      }
      option.grid.bottom = 8
    }
    const muted = cssv('--baseline')
    return {
      ...option,
      series: [
        {
          type: 'bar',
          data: labels.map((label, i) => ({
            value: values[i],
            // the Other bucket must not impersonate a real category
            itemStyle: isOther(label)
              ? { color: muted, borderRadius: [5, 5, 5, 5] }
              : { color: c1, borderRadius: [5, 5, 5, 5] },
          })),
          barMaxWidth: 42,
          cursor: props.selectable ? 'pointer' : 'default',
          emphasis: { itemStyle: { color: cssv('--blue-600') } },
        },
      ],
    }
  }

  if (type === 'Line Chart' || type === 'Area Chart') {
    const isArea = type === 'Area Chart'
    const option = baseCartesian(labels)
    option.xAxis.boundaryGap = false
    return {
      ...option,
      series: [
        {
          type: 'line',
          data: values,
          smooth: 0.42,
          symbol: 'circle',
          symbolSize: 8,
          showSymbol: false,
          lineStyle: { width: 2.5, color: c1, cap: 'round', join: 'round' },
          itemStyle: { color: c1, borderColor: cssv('--panel'), borderWidth: 2 },
          areaStyle: isArea
            ? {
                color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
                  { offset: 0, color: echarts.color.modifyAlpha(c1, 0.28) },
                  { offset: 1, color: echarts.color.modifyAlpha(c1, 0) },
                ]),
              }
            : undefined,
        },
      ],
    }
  }

  if (type === 'Pie Chart' || type === 'Donut Chart') {
    const isDonut = type === 'Donut Chart'
    const total = values.reduce((a, v) => a + (Number(v) || 0), 0)
    return {
      tooltip: {
        ...tooltipChrome('item'),
        confine: true,
        // pin the tooltip to the top of the chart so it never lands on the
        // donut's center total; follow the cursor's x, clamped inside the chart
        position: (point, params, dom, rect, size) => {
          const chartW = size.viewSize[0]
          const tipW = size.contentSize[0]
          const x = Math.min(Math.max(point[0] - tipW / 2, 4), chartW - tipW - 4)
          return [x, 4]
        },
      },
      legend: {
        bottom: 0,
        icon: 'roundRect',
        itemWidth: 10,
        itemHeight: 10,
        itemGap: 14,
        type: 'scroll',
        textStyle: {
          color: cssv('--ink-2'),
          fontSize: 12.5,
          fontWeight: 600,
          fontFamily: SANS,
        },
      },
      series: [
        {
          type: 'pie',
          radius: isDonut ? ['58%', '82%'] : '82%',
          center: ['50%', '42%'],
          padAngle: 2,
          cursor: props.selectable ? 'pointer' : 'default',
          data: labels.map((label, i) => ({
            name: label,
            value: values[i],
            itemStyle: {
              color: isOther(label) ? cssv('--baseline') : palette[i % palette.length],
            },
          })),
          itemStyle: { borderColor: cssv('--panel'), borderWidth: 2, borderRadius: 3 },
          label: { show: false },
          emphasis: {
            label: { show: false },
            itemStyle: { shadowBlur: 8, shadowColor: 'rgba(0,0,0,0.15)' },
          },
        },
      ],
      graphic: isDonut
        ? [
            {
              type: 'text',
              left: 'center',
              top: '36%',
              style: {
                text: formatNumber(total, { compact: total >= 100000 }),
                fill: cssv('--ink'),
                fontSize: 22,
                fontWeight: 800,
                fontFamily: SANS,
                textAlign: 'center',
              },
            },
            {
              type: 'text',
              left: 'center',
              top: '46%',
              style: {
                text: 'TOTAL',
                fill: cssv('--muted'),
                fontSize: 10,
                fontFamily: MONO,
                textAlign: 'center',
              },
            },
          ]
        : [],
    }
  }

  return {}
}

function buildGauge(palette) {
  const c1 = palette[(props.accent || 0) % palette.length]
  const value = Number(props.result?.value) || 0
  const target = Number(props.target) || 0
  // with a target: % achieved; without: assume the value already is a percent
  const pct = target ? (value / target) * 100 : value <= 1 ? value * 100 : value
  return {
    tooltip: {
      ...tooltipChrome('item'),
      formatter: () =>
        target
          ? t('{0} of {1}', formatNumber(value, { compact: value >= 100000 }), formatNumber(target, { compact: target >= 100000 }))
          : `${Math.round(pct)}%`,
    },
    series: [
      {
        type: 'gauge',
        startAngle: 195,
        endAngle: -15,
        center: ['50%', '68%'],
        radius: '105%',
        min: 0,
        max: 100,
        progress: { show: true, roundCap: true, width: 14, itemStyle: { color: c1 } },
        axisLine: { roundCap: true, lineStyle: { width: 14, color: [[1, cssv('--panel-3')]] } },
        pointer: { show: false },
        axisTick: { show: false },
        splitLine: { show: false },
        axisLabel: { show: false },
        detail: {
          valueAnimation: true,
          formatter: (v) => `${Math.round(v)}%`,
          color: cssv('--ink'),
          fontSize: 26,
          fontWeight: 800,
          fontFamily: SANS,
          offsetCenter: [0, '-12%'],
        },
        data: [{ value: Math.max(0, Math.min(pct, 100)) }],
      },
    ],
  }
}

function buildMultiSeries(palette, type) {
  const result = props.result || {}
  const rawRows = result.rows || [] // x axis
  const rawCols = result.cols || [] // one series each
  const at = (ri, ci) => Number(result.values?.[ri]?.[ci]) || 0

  // keep the biggest series, fold the tail so the legend stays readable
  const ranked = rawCols
    .map((_c, ci) => [ci, rawRows.reduce((sum, _r, ri) => sum + at(ri, ci), 0)])
    .sort((a, b) => b[1] - a[1])
  const keep = ranked.slice(0, MAX_SERIES).map((r) => r[0])
  const rest = ranked.slice(MAX_SERIES).map((r) => r[0])

  const xs = sortWeekdays(rawRows)
  const xIndex = xs.map((label) => rawRows.indexOf(label))

  const defs = keep.map((ci) => ({
    name: rawCols[ci],
    values: xIndex.map((ri) => at(ri, ci)),
  }))
  if (rest.length) {
    defs.push({
      name: otherLabel(rest.length),
      values: xIndex.map((ri) => rest.reduce((sum, ci) => sum + at(ri, ci), 0)),
      other: true,
    })
  }

  const stacked = type === 'Stacked Bar'
  const isLine = type === 'Line Chart' || type === 'Area Chart'
  const isArea = type === 'Area Chart'
  const option = baseCartesian(xs)
  option.grid.bottom = 26 // room for the legend
  option.xAxis.boundaryGap = !isLine
  if (xs.length > 10) {
    option.xAxis.axisLabel = { ...option.xAxis.axisLabel, rotate: 42, fontSize: 9, hideOverlap: true }
    option.grid.bottom = 30
  }

  return {
    ...option,
    legend: {
      bottom: 0,
      icon: 'roundRect',
      itemWidth: 10,
      itemHeight: 10,
      itemGap: 14,
      type: 'scroll',
      textStyle: {
        color: cssv('--ink-2'),
        fontSize: 12,
        fontWeight: 600,
        fontFamily: SANS,
      },
    },
    series: defs.map((def, i) => {
      const color = def.other ? cssv('--baseline') : palette[i % palette.length]
      return {
        name: def.name,
        type: isLine ? 'line' : 'bar',
        data: def.values,
        ...(stacked ? { stack: 'total' } : {}),
        ...(isLine
          ? {
              smooth: 0.42,
              symbol: 'circle',
              symbolSize: 7,
              showSymbol: false,
              lineStyle: { width: 2.5, color, cap: 'round', join: 'round' },
              itemStyle: { color },
              areaStyle: isArea
                ? { color: echarts.color.modifyAlpha(color, stacked ? 0.5 : 0.22) }
                : undefined,
              ...(isArea && stacked ? { stack: 'total' } : {}),
            }
          : {
              barMaxWidth: stacked ? 30 : 22,
              itemStyle: { color, borderRadius: stacked ? 2 : [4, 4, 0, 0] },
            }),
      }
    }),
  }
}

function buildScatter(palette) {
  const c1 = palette[(props.accent || 0) % palette.length]
  const points = props.result?.points || []
  const sized = points.some((p) => p.size != null)
  const maxSize = sized ? Math.max(...points.map((p) => Number(p.size) || 0), 1) : 1
  const xLabel = prettyLabel(props.result?.x_label) || 'X'
  const yLabel = prettyLabel(props.result?.y_label) || 'Y'
  const fmt = (v, f) => (f ? formatValue(v, f) : formatNumber(v))

  const valueAxis = (name, extra) => ({
    type: 'value',
    name,
    nameTextStyle: { color: cssv('--faint'), fontSize: 9.5, fontFamily: MONO },
    splitLine: { lineStyle: { color: cssv('--grid-line'), width: 1 } },
    axisLine: { show: false },
    axisTick: { show: false },
    scale: true,
    axisLabel: {
      color: cssv('--faint'),
      fontSize: 9,
      fontFamily: MONO,
      formatter: (v) => formatNumber(v, { compact: true }),
    },
    ...extra,
  })

  return {
    grid: { left: 6, right: 18, top: 22, bottom: 6, containLabel: true },
    tooltip: {
      ...tooltipChrome('item'),
      formatter: (p) => {
        const [x, y, size] = p.value
        const lines = [
          `<b>${p.name}</b>`,
          `${xLabel}: ${fmt(x, props.result?.x_format)}`,
          `${yLabel}: ${fmt(y, props.result?.y_format)}`,
        ]
        if (sized) lines.push(`Size: ${formatNumber(size)}`)
        return lines.join('<br/>')
      },
    },
    xAxis: valueAxis(xLabel, { nameLocation: 'middle', nameGap: 22 }),
    yAxis: valueAxis(yLabel, { nameLocation: 'end', nameGap: 10 }),
    series: [
      {
        type: 'scatter',
        data: points.map((p) => ({
          name: p.label,
          value: [Number(p.x) || 0, Number(p.y) || 0, Number(p.size) || 0],
        })),
        symbolSize: sized
          ? (val) => 10 + Math.sqrt((val[2] || 0) / maxSize) * 26
          : 13,
        itemStyle: {
          color: echarts.color.modifyAlpha(c1, 0.6),
          borderColor: c1,
          borderWidth: 1.5,
        },
        emphasis: { itemStyle: { color: c1, shadowBlur: 8, shadowColor: 'rgba(0,0,0,0.18)' } },
        cursor: props.selectable ? 'pointer' : 'default',
      },
    ],
  }
}

function buildRadar(palette) {
  const c1 = palette[(props.accent || 0) % palette.length]
  const result = props.result || {}
  let axes = []
  let webs = [] // [{name, values[]}]

  if (result.result_type === 'matrix') {
    // group_by (rows) are the spokes, group_by2 (columns) are the compared entities
    const rawRows = result.rows || []
    const rawCols = result.cols || []
    const rowTotals = rawRows.map((_r, ri) =>
      rawCols.reduce((sum, _c, ci) => sum + (Number(result.values?.[ri]?.[ci]) || 0), 0)
    )
    axes = topPairs(rawRows, rowTotals, MAX_RADAR_AXES).map((p) => p[0])
    webs = rawCols.slice(0, MAX_RADAR_SERIES).map((colName) => {
      const ci = rawCols.indexOf(colName)
      return {
        name: colName,
        values: axes.map((r) => Number(result.values?.[rawRows.indexOf(r)]?.[ci]) || 0),
      }
    })
  } else {
    const pairs = topPairs(result.labels || [], result.values || [], MAX_RADAR_AXES)
    axes = pairs.map((p) => p[0])
    webs = [{ name: t('Value'), values: pairs.map((p) => p[1]) }]
  }

  const max = Math.max(1, ...webs.flatMap((w) => w.values))
  const multi = webs.length > 1
  return {
    tooltip: tooltipChrome('item'),
    legend: multi
      ? {
          bottom: 0,
          icon: 'roundRect',
          itemWidth: 10,
          itemHeight: 10,
          itemGap: 14,
          textStyle: {
            color: cssv('--ink-2'),
            fontSize: 12,
            fontWeight: 600,
            fontFamily: SANS,
          },
        }
      : undefined,
    radar: {
      indicator: axes.map((name) => ({ name, max: max * 1.08 })),
      radius: '64%',
      center: ['50%', multi ? '46%' : '52%'],
      splitNumber: 4,
      axisName: {
        color: cssv('--ink-2'),
        fontSize: 10.5,
        fontWeight: 600,
        fontFamily: SANS,
      },
      splitLine: { lineStyle: { color: cssv('--grid-line') } },
      splitArea: { areaStyle: { color: [cssv('--panel'), cssv('--panel-2')], opacity: 0.55 } },
      axisLine: { lineStyle: { color: cssv('--grid-line') } },
    },
    series: [
      {
        type: 'radar',
        data: webs.map((web, i) => {
          const color = multi ? palette[i % palette.length] : c1
          return {
            name: web.name,
            value: web.values,
            symbol: 'circle',
            symbolSize: 5,
            lineStyle: { width: 2.2, color },
            itemStyle: { color },
            areaStyle: { color: echarts.color.modifyAlpha(color, multi ? 0.14 : 0.2) },
          }
        }),
      },
    ],
  }
}

function buildRings(palette) {
  const target = Number(props.target) || 0
  const pairs = topPairs(props.result?.labels || [], props.result?.values || [], MAX_RINGS)
  const labels = pairs.map((p) => p[0])
  const raw = pairs.map((p) => p[1])
  const total = raw.reduce((a, v) => a + v, 0) || 1
  // with a target every ring is progress toward it; without, it's share of total
  const pct = raw.map((v) => Math.max(0, Math.min((target ? v / target : v / total) * 100, 100)))
  const pctByLabel = Object.fromEntries(labels.map((l, i) => [l, pct[i]]))
  const rawByLabel = Object.fromEntries(labels.map((l, i) => [l, raw[i]]))

  // Every label is a series of its own, so that it can have its own colour and
  // its own line in the legend. They share one stack, and the track is that
  // column's own background: series side by side divide the width of a ring
  // between them, and from the second on there was none left to draw with.
  const ring = (label, i) => ({
    name: label,
    type: 'bar',
    coordinateSystem: 'polar',
    stack: 'rings',
    data: labels.map((_l, j) => (j === i ? pct[i] : null)),
    roundCap: true,
    barWidth: 11,
    itemStyle: { color: palette[i % palette.length] },
    showBackground: i === 0,
    backgroundStyle: { color: cssv('--panel-3') },
  })

  return {
    tooltip: {
      ...tooltipChrome('item'),
      formatter: (p) =>
        `<b>${p.seriesName}</b> ${formatNumber(rawByLabel[p.seriesName])} · ${Math.round(
          pctByLabel[p.seriesName]
        )}%`,
    },
    legend: {
      orient: 'vertical',
      right: 4,
      top: 'middle',
      icon: 'roundRect',
      itemWidth: 10,
      itemHeight: 10,
      itemGap: 11,
      textStyle: {
        color: cssv('--ink-2'),
        fontSize: 12,
        fontWeight: 600,
        fontFamily: SANS,
      },
      formatter: (name) => `${name}  ${Math.round(pctByLabel[name] || 0)}%`,
    },
    polar: { radius: ['30%', '86%'], center: ['30%', '50%'] },
    angleAxis: { max: 100, startAngle: 90, show: false },
    radiusAxis: { type: 'category', data: labels, show: false },
    series: labels.map(ring),
  }
}

function buildHeatmap(palette) {
  const c1 = palette[(props.accent || 0) % palette.length]
  const rows = sortWeekdays(props.result?.rows || [])
  const cols = sortWeekdays(props.result?.cols || [])
  const rawRows = props.result?.rows || []
  const rawCols = props.result?.cols || []
  const valueAt = (r, c) => {
    const ri = rawRows.indexOf(r)
    const ci = rawCols.indexOf(c)
    return (props.result?.values?.[ri] || [])[ci] || 0
  }
  const data = []
  let maxV = 0
  rows.forEach((r, y) => {
    cols.forEach((c, x) => {
      const v = valueAt(r, c)
      maxV = Math.max(maxV, v)
      data.push([x, y, v])
    })
  })
  return {
    grid: { left: 8, right: 8, top: 8, bottom: 4, containLabel: true },
    tooltip: {
      ...tooltipChrome('item'),
      formatter: (p) => {
        const row = axisLabel(rows[rows.length - 1 - p.value[1]], props.query?.group_by?.time_grain)
        const col = axisLabel(cols[p.value[0]], props.query?.group_by2?.time_grain)
        return `<b>${row} ${col}</b> ${formatNumber(p.value[2])}`
      },
    },
    xAxis: {
      type: 'category',
      data: cols,
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: { color: cssv('--faint'), fontSize: 9, fontFamily: MONO },
    },
    yAxis: {
      type: 'category',
      data: [...rows].reverse(),
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: { color: cssv('--faint'), fontSize: 9, fontFamily: MONO },
    },
    visualMap: {
      show: false,
      min: 0,
      max: maxV || 1,
      inRange: { color: [echarts.color.modifyAlpha(c1, 0.07), c1] },
    },
    series: [
      {
        type: 'heatmap',
        // y axis is reversed for top-down reading
        data: data.map(([x, y, v]) => [x, rows.length - 1 - y, v]),
        itemStyle: { borderColor: cssv('--panel'), borderWidth: 2, borderRadius: 3 },
        emphasis: { itemStyle: { shadowBlur: 6, shadowColor: 'rgba(0,0,0,0.2)' } },
        label: { show: false },
      },
    ],
  }
}

function render() {
  ensureChart()
  if (!chart) return
  chart.setOption(localize(buildOption()), { notMerge: true })
}

/**
 * The language pass over a finished option, so no builder has to know about
 * it. Month and weekday labels are rewritten for reading (2026-01 becomes
 * Jan 2026 or يناير 2026). Right to left, time runs from the right, value
 * axes sit on the right, and anything pinned to one side moves to the other.
 * Ordering already happened on the raw labels, so translating here cannot
 * scramble the calendar order.
 */
function localize(opt) {
  const q = props.query || {}
  const rowGrain = q.group_by?.time_grain
  const colGrain = q.group_by2?.time_grain
  const heat = props.widgetType === 'Heatmap'
  const xs = [].concat(opt.xAxis || [])
  const ys = [].concat(opt.yAxis || [])
  const relabel = (axis, grain) => {
    if (grain && axis?.type === 'category' && Array.isArray(axis.data)) {
      axis.data = axis.data.map((v) => axisLabel(v, grain))
    }
  }
  xs.forEach((a) => relabel(a, heat ? colGrain : rowGrain))
  if (heat) ys.forEach((a) => relabel(a, rowGrain))
  if (opt.radar?.indicator && rowGrain) {
    opt.radar.indicator = opt.radar.indicator.map((i) => ({ ...i, name: axisLabel(i.name, rowGrain) }))
  }

  if (!isRtl.value) return opt
  xs.forEach((a) => (a.inverse = !a.inverse))
  ys.forEach((a) => (a.position = a.position === 'right' ? 'left' : 'right'))
  const swapSides = (o) => {
    if (!o || typeof o !== 'object' || o.left === 'center' || o.right === 'center') return
    if (o.left === undefined && o.right === undefined) return
    const { left, right } = o
    o.left = right
    o.right = left
  }
  ;[].concat(opt.grid || []).forEach(swapSides)
  ;[].concat(opt.legend || []).forEach(swapSides)
  ;[].concat(opt.graphic || []).forEach(swapSides)
  // what sits off centre to leave room for its legend moves with the legend
  ;[].concat(opt.polar || [], opt.series || []).forEach((o) => {
    if (/%$/.test(o.center?.[0])) o.center = [`${100 - parseFloat(o.center[0])}%`, o.center[1]]
  })
  const FLIP = { right: 'left', left: 'right', insideRight: 'insideLeft', insideLeft: 'insideRight' }
  ;[].concat(opt.series || []).forEach((s) => {
    if (s.label?.position && FLIP[s.label.position]) s.label = { ...s.label, position: FLIP[s.label.position] }
  })
  if (opt.tooltip) {
    opt.tooltip.extraCssText = (opt.tooltip.extraCssText || '') + 'direction:rtl;text-align:right;'
  }
  return opt
}
</script>

<style scoped>
.pbars {
  display: flex;
  flex-direction: column;
  gap: 14px;
  height: 100%;
  overflow-y: auto;
}
.pbar-h {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 10px;
  font-size: 13px;
  color: var(--ink-2);
  margin-bottom: 6px;
}
.pbar-l {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pbar-v {
  font-weight: 700;
  color: var(--ink);
  flex: none;
}
.prog {
  height: 8px;
  border-radius: 99px;
  background: var(--panel-3);
  overflow: hidden;
}
.prog i {
  display: block;
  height: 100%;
  border-radius: 99px;
  transition: width 0.35s ease;
}
.pbar-c {
  margin-top: 5px;
  font-size: 11px;
  color: var(--faint);
}
.bare {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  font-size: 12.5px;
  color: var(--faint);
}
.pbar-empty {
  color: var(--muted);
  font-size: 13px;
}
</style>
