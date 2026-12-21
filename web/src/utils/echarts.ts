/**
 * ECharts 按需注册入口。
 *
 * 仅由渲染图表的懒加载视图（Dashboard.vue / ReportDetail.vue）导入，
 * 避免把 echarts 打进首屏主包。导入本模块即完成注册，须在图表渲染前执行。
 */
import { use } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { LineChart, BarChart } from 'echarts/charts'
import {
  TitleComponent,
  TooltipComponent,
  GridComponent,
  LegendComponent,
} from 'echarts/components'

use([
  CanvasRenderer,
  LineChart,
  BarChart,
  TitleComponent,
  TooltipComponent,
  GridComponent,
  LegendComponent,
])
