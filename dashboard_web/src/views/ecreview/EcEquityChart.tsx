import { useEffect, useRef } from "react";
import {
  createChart,
  type AreaData,
  type IChartApi,
  type ISeriesApi,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { makeCstChartTimeOptions } from "@/lib/format";
import { useChartPalette } from "@/lib/theme";
import type { EquityPoint } from "./types";

interface Props {
  points: EquityPoint[];
}

/**
 * EC 账户权益曲线图(lightweight-charts@4 AreaSeries)：
 * - ResizeObserver 自适应尺寸，卸载时调用 chart.remove()
 * - useChartPalette() 实时响应深/浅主题切换
 * - makeCstChartTimeOptions 统一坐标轴与十字线为北京时间
 */
export function EcEquityChart({ points }: Props) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<"Area"> | null>(null);
  const { palette } = useChartPalette();

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const cstOpts = makeCstChartTimeOptions({
      borderColor: palette.timeScale.borderColor,
      timeVisible: true,
      secondsVisible: false,
    });

    const chart = createChart(el, {
      width: el.clientWidth || 640,
      height: el.clientHeight || 230,
      layout: palette.layout,
      grid: palette.grid,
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

    const series = chart.addAreaSeries({
      lineColor: palette.colors.accent,
      topColor: "rgba(59,130,246,0.28)",
      bottomColor: "rgba(59,130,246,0.02)",
      lineWidth: 2,
    });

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
      seriesRef.current = null;
      chartRef.current = null;
      chart.remove();
    };
    // 仅挂载/卸载创建与销毁，主题变化由下方 effect 增量同步
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const chart = chartRef.current;
    const series = seriesRef.current;
    if (!chart || !series) return;

    const cstOpts = makeCstChartTimeOptions({
      borderColor: palette.timeScale.borderColor,
      timeVisible: true,
      secondsVisible: false,
    });
    chart.applyOptions({
      layout: palette.layout,
      grid: palette.grid,
      rightPriceScale: { borderColor: palette.rightPriceScale.borderColor },
      ...cstOpts,
    });
    series.applyOptions({ lineColor: palette.colors.accent });
  }, [palette]);

  useEffect(() => {
    const chart = chartRef.current;
    const series = seriesRef.current;
    if (!chart || !series) return;

    const data: AreaData<Time>[] = points.map((p) => ({
      time: p.time as UTCTimestamp,
      value: p.value,
    }));
    series.setData(data);
    if (data.length > 0) {
      chart.timeScale().fitContent();
    }
  }, [points]);

  return (
    <div className="card">
      <div className="card-header">
        <div className="card-title">📈 账户权益曲线 (Equity Curve)</div>
        <span className="muted" style={{ fontSize: 11 }}>
          北京时间 (UTC+8)
        </span>
      </div>
      <div className="card-body" style={{ padding: 8 }}>
        <div className="ec-equity-host" id="ec-rev-equity-chart">
          <div ref={containerRef} className="ec-chart-canvas" />
          {points.length === 0 && <div className="ec-chart-empty">暂无资金曲线数据</div>}
        </div>
      </div>
    </div>
  );
}
