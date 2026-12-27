import { useEffect, useRef } from "react";
import {
  createChart,
  CrosshairMode,
  LineStyle,
  type CandlestickData,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { makeCstChartTimeOptions } from "@/lib/format";
import { useChartPalette } from "@/lib/theme";
import {
  alignBarTime,
  type ChartBar,
  type ExtraPriceLine,
  type FocusRange,
  type OrderItem,
  type SignalItem,
  type SnapshotItem,
  type TradeItem,
} from "./types";

interface Props {
  bars: ChartBar[];
  trades: TradeItem[];
  signals: SignalItem[];
  orders: OrderItem[];
  timeframe: string;
  showRejects: boolean;
  showZones: boolean;
  showPlanLines: boolean;
  activeSnapshot: SnapshotItem | null;
  extraLines: ExtraPriceLine[];
  focusRange: FocusRange | null;
  isFullscreen?: boolean;
  onExitFullscreen?: () => void;
}

/**
 * PA K 线复盘图组件(lightweight-charts@4)：
 * - ResizeObserver 自动适配容器尺寸(桌面拖拽分栏、全屏、手机旋转)
 * - useChartPalette() 实时同步深/浅主题
 * - makeCstChartTimeOptions 统一坐标轴与十字线为北京时间(不改底层 UTC epoch)
 * - 卸载时清理 ResizeObserver 并调用 chart.remove()
 */
export function PaKlineChart({
  bars,
  trades,
  signals,
  orders,
  timeframe,
  showRejects,
  showZones,
  showPlanLines,
  activeSnapshot,
  extraLines,
  focusRange,
  isFullscreen,
  onExitFullscreen,
}: Props) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const priceLinesRef = useRef<IPriceLine[]>([]);
  const { palette } = useChartPalette();

  // 初始化 Lightweight Charts 实例与 ResizeObserver
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const cstOpts = makeCstChartTimeOptions({
      timeVisible: true,
      secondsVisible: false,
      borderColor: palette.timeScale.borderColor,
    });

    const chart = createChart(el, {
      layout: palette.layout,
      grid: palette.grid,
      crosshair: { mode: CrosshairMode.Normal },
      rightPriceScale: { borderColor: palette.rightPriceScale.borderColor },
      handleScroll: {
        mouseWheel: true,
        pressedMouseMove: true,
        horzTouchDrag: true,
        vertTouchDrag: true,
      },
      handleScale: {
        axisPressedMouseMove: true,
        mouseWheel: true,
        pinch: true,
      },
      ...cstOpts,
    });

    const series = chart.addCandlestickSeries(palette.candles);
    chartRef.current = chart;
    seriesRef.current = series;

    const ro = new ResizeObserver(() => {
      if (el.clientWidth > 0 && el.clientHeight > 0) {
        chart.applyOptions({ width: el.clientWidth, height: el.clientHeight });
      }
    });
    ro.observe(el);

    return () => {
      ro.disconnect();
      priceLinesRef.current = [];
      seriesRef.current = null;
      chartRef.current = null;
      chart.remove();
    };
    // 仅挂载/卸载时创建和销毁实例，主题变化由下方 effect 增量更新
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 主题切换时即时同步图表调色板(保留 CST 时间格式化)
  useEffect(() => {
    const chart = chartRef.current;
    const series = seriesRef.current;
    if (!chart || !series) return;

    const cstOpts = makeCstChartTimeOptions({
      timeVisible: true,
      secondsVisible: false,
      borderColor: palette.timeScale.borderColor,
    });
    chart.applyOptions({
      layout: palette.layout,
      grid: palette.grid,
      rightPriceScale: { borderColor: palette.rightPriceScale.borderColor },
      ...cstOpts,
    });
    series.applyOptions(palette.candles);
  }, [palette]);

  // 更新 K 线数据并自适应视野
  useEffect(() => {
    const series = seriesRef.current;
    const chart = chartRef.current;
    if (!series || !chart) return;

    const candleData: CandlestickData<Time>[] = bars.map((b) => ({
      time: b.time as UTCTimestamp,
      open: b.open,
      high: b.high,
      low: b.low,
      close: b.close,
    }));
    series.setData(candleData);
    if (candleData.length > 0) {
      chart.timeScale().fitContent();
    }
  }, [bars]);

  // 渲染交易/委托/被拒信号标记
  useEffect(() => {
    const series = seriesRef.current;
    if (!series) return;

    const pal = palette.colors;
    const markers: SeriesMarker<Time>[] = [];

    for (const t of trades) {
      const isLong = t.side === "LONG";
      markers.push({
        time: alignBarTime(t.open_ts, timeframe) as UTCTimestamp,
        position: isLong ? "belowBar" : "aboveBar",
        color: isLong ? pal.bull : pal.bear,
        shape: isLong ? "arrowUp" : "arrowDown",
        text: `${t.side} ${t.open_scenario}`,
      });
      const win = Number(t.net_pnl) >= 0;
      const rVal = Number(t.realized_r);
      markers.push({
        time: alignBarTime(t.close_ts, timeframe) as UTCTimestamp,
        position: isLong ? "aboveBar" : "belowBar",
        color: win ? pal.accent : pal.warn,
        shape: "circle",
        text: `${t.close_reason} (${rVal >= 0 ? "+" : ""}${rVal.toFixed(2)}R)`,
      });
    }

    if (trades.length === 0) {
      for (const o of orders) {
        const isLong = o.side === "LONG";
        markers.push({
          time: alignBarTime(o.ts_event, timeframe) as UTCTimestamp,
          position: isLong ? "belowBar" : "aboveBar",
          color: pal.warn,
          shape: isLong ? "arrowUp" : "arrowDown",
          text: `${o.purpose} ${o.order_type}`,
        });
      }
    }

    if (showRejects) {
      for (const s of signals) {
        if (s.risk_decision === "REJECTED") {
          markers.push({
            time: alignBarTime(s.ts_event, timeframe) as UTCTimestamp,
            position: "aboveBar",
            color: pal.muted,
            shape: "circle",
            text: `拒:${s.reject_reason || ""}`,
          });
        }
      }
    }

    markers.sort((a, b) => Number(a.time) - Number(b.time));
    series.setMarkers(markers);
  }, [trades, signals, orders, timeframe, showRejects, palette]);

  // 渲染关键区(1H KeyZones / 单周期 TR)与入场/止损/止盈计划线
  useEffect(() => {
    const series = seriesRef.current;
    if (!series) return;

    for (const line of priceLinesRef.current) {
      series.removePriceLine(line);
    }
    priceLinesRef.current = [];

    const pal = palette.colors;
    const isSingleTf = Boolean(activeSnapshot?.indicators?.brooks_cycle);

    if (showZones && isSingleTf && activeSnapshot?.indicators) {
      const ind = activeSnapshot.indicators;
      if (ind.tr_active === "true" && ind.tr_high && ind.tr_low) {
        priceLinesRef.current.push(
          series.createPriceLine({
            price: Number(ind.tr_high),
            color: pal.warn,
            lineWidth: 1,
            lineStyle: LineStyle.Dotted,
            axisLabelVisible: true,
            title: "TR上沿",
          }),
        );
        priceLinesRef.current.push(
          series.createPriceLine({
            price: Number(ind.tr_low),
            color: pal.warn,
            lineWidth: 1,
            lineStyle: LineStyle.Dotted,
            axisLabelVisible: true,
            title: "TR下沿",
          }),
        );
      }
    }

    if (showZones && activeSnapshot?.htf_zones?.length) {
      const prefix = isSingleTf ? "单周期" : "1H";
      for (const z of activeSnapshot.htf_zones) {
        const isRes = (z.role || "").includes("RESISTANCE");
        const color = isRes ? pal.resZone : pal.supZone;
        priceLinesRef.current.push(
          series.createPriceLine({
            price: Number(z.low),
            color,
            lineWidth: 1,
            lineStyle: LineStyle.Dashed,
            axisLabelVisible: false,
            title: isRes ? `${prefix}阻力下沿` : `${prefix}支撑下沿`,
          }),
        );
        priceLinesRef.current.push(
          series.createPriceLine({
            price: Number(z.high),
            color,
            lineWidth: 1,
            lineStyle: LineStyle.Dashed,
            axisLabelVisible: false,
            title: isRes ? `${prefix}阻力上沿` : `${prefix}支撑上沿`,
          }),
        );
      }
    }

    if (showPlanLines) {
      for (const line of extraLines) {
        if (line.price !== null && line.price !== undefined && line.price !== "" && !Number.isNaN(Number(line.price))) {
          priceLinesRef.current.push(
            series.createPriceLine({
              price: Number(line.price),
              color: pal[line.colorKey],
              lineWidth: 2,
              lineStyle: LineStyle.Solid,
              axisLabelVisible: true,
              title: line.title,
            }),
          );
        }
      }
    }
  }, [activeSnapshot, extraLines, showZones, showPlanLines, palette]);

  // 点击审计表行时自动定位 K 线时间窗(±2 小时)
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart || !focusRange) return;

    const startSec = Math.floor(focusRange.startMs / 1000) - 3600 * 2;
    const endSec = Math.floor((focusRange.endMs || focusRange.startMs) / 1000) + 3600 * 2;
    try {
      chart.timeScale().setVisibleRange({
        from: startSec as UTCTimestamp,
        to: endSec as UTCTimestamp,
      });
    } catch {
      // 超出当前 K 线区间时忽略
    }
  }, [focusRange]);

  return (
    <div className="chart-pane">
      {isFullscreen && onExitFullscreen && (
        <div className="chart-fs-exit-bar">
          <button type="button" className="btn btn-sm" onClick={onExitFullscreen}>
            ✕ 退出全屏
          </button>
        </div>
      )}
      <div ref={containerRef} id="chart-container" className="pa-chart-container" />
      {bars.length === 0 && (
        <div className="chart-empty-overlay" id="chart-empty-overlay">
          当前运行记录暂无所选周期的 K 线快照
        </div>
      )}
    </div>
  );
}
