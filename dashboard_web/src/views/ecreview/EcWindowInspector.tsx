import { useEffect, useRef, useState } from "react";
import {
  createChart,
  CrosshairMode,
  type CandlestickData,
  type IChartApi,
  type ISeriesApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { apiGet, qs } from "@/lib/api";
import { fmtTs, makeCstChartTimeOptions } from "@/lib/format";
import { useChartPalette } from "@/lib/theme";
import { toNum, type EventBar, type EventBarsResponse, type EventTradeItem } from "./types";

interface Props {
  trade: EventTradeItem | null;
}

const WINDOW_PAD_MS = 15 * 60_000;

/**
 * 单窗 1m 现货 K 线定位与交易检查器(lightweight-charts@4 CandlestickSeries)：
 * - 点击下方事件交易行后拉取 `/api/event/bars` 并叠加开盘/结算标记
 * - ResizeObserver 自适应尺寸、卸载调用 chart.remove()、useChartPalette() 同步深/浅主题
 */
export function EcWindowInspector({ trade }: Props) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const reqSeqRef = useRef(0);

  const [bars, setBars] = useState<EventBar[]>([]);
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const { palette } = useChartPalette();

  // 初始化 1m K 线图实例与 ResizeObserver
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const cstOpts = makeCstChartTimeOptions({
      borderColor: palette.timeScale.borderColor,
      timeVisible: true,
      secondsVisible: false,
    });

    const chart = createChart(el, {
      width: el.clientWidth || 420,
      height: el.clientHeight || 195,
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
      seriesRef.current = null;
      chartRef.current = null;
      chart.remove();
    };
    // 仅挂载/卸载创建与销毁，主题同步交由下方 effect
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 深/浅主题实时同步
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
    series.applyOptions(palette.candles);
  }, [palette]);

  // 选中交易变化时拉取该窗口前后 15 分钟的 1m 现货 K 线(带序号防竞态)
  useEffect(() => {
    const seq = ++reqSeqRef.current;
    if (!trade) {
      setBars([]);
      setLoading(false);
      setErrorMsg(null);
      return;
    }

    setLoading(true);
    setErrorMsg(null);

    const query = qs({
      symbol: trade.symbol,
      start_ts: trade.window_start_ts - WINDOW_PAD_MS,
      end_ts: trade.window_end_ts + WINDOW_PAD_MS,
    });

    apiGet<EventBarsResponse>(`/api/event/bars${query}`)
      .then((res) => {
        if (seq !== reqSeqRef.current) return;
        setBars(Array.isArray(res?.bars) ? res.bars : []);
        setLoading(false);
      })
      .catch((err: any) => {
        if (seq !== reqSeqRef.current) return;
        setBars([]);
        setLoading(false);
        setErrorMsg(err?.message || "未知错误");
      });
  }, [trade]);

  // 渲染 K 线数据与开盘/结算标记
  useEffect(() => {
    const chart = chartRef.current;
    const series = seriesRef.current;
    if (!chart || !series) return;

    if (!trade || bars.length === 0) {
      series.setData([]);
      series.setMarkers([]);
      return;
    }

    const candleData: CandlestickData<Time>[] = bars.map((b) => ({
      time: b.time as UTCTimestamp,
      open: b.open,
      high: b.high,
      low: b.low,
      close: b.close,
    }));
    series.setData(candleData);

    const pnlNum = toNum(trade.net_pnl_usdt);
    const isUp = trade.outcome === "UP";
    const pal = palette.colors;
    const markers: SeriesMarker<Time>[] = [
      {
        time: Math.floor(trade.window_start_ts / 1000) as UTCTimestamp,
        position: isUp ? "belowBar" : "aboveBar",
        color: isUp ? pal.bull : pal.bear,
        shape: isUp ? "arrowUp" : "arrowDown",
        text: `${trade.outcome} @${trade.entry_price}`,
      },
      {
        time: Math.floor(trade.window_end_ts / 1000) as UTCTimestamp,
        position: "aboveBar",
        color: pnlNum >= 0 ? pal.bull : pal.bear,
        shape: "circle",
        text: `${trade.close_reason}`,
      },
    ];
    markers.sort((a, b) => Number(a.time) - Number(b.time));
    series.setMarkers(markers);
    chart.timeScale().fitContent();
  }, [bars, trade, palette]);

  const pnlNum = trade ? toNum(trade.net_pnl_usdt) : 0;
  const probWin = trade ? toNum(trade.model_prob_win) : 0;
  const evPred = trade ? toNum(trade.net_ev_predicted) : 0;
  const roi = trade ? toNum(trade.roi_on_stake) : 0;

  return (
    <div className="card">
      <div className="card-header">
        <div className="card-title" id="ec-rev-inspector-title">
          {trade
            ? `${trade.symbol} · ${trade.horizon_tag} · ${trade.outcome} (${trade.close_reason})`
            : "🔍 单窗 1m 现货 K 线定位（点击下方交易行）"}
        </div>
      </div>

      <div className="card-body" style={{ padding: 10 }}>
        <div id="ec-rev-inspector-detail">
          {trade ? (
            <>
              <div className="metric-grid ec-inspector-metrics">
                <div className="metric-box">
                  <div className="k">预测胜率 / 预期EV</div>
                  <div className="v mono">
                    {probWin}% / {evPred >= 0 ? "+" : ""}
                    {evPred}%
                  </div>
                </div>
                <div className="metric-box">
                  <div className="k">买入价 / 结算价</div>
                  <div className="v mono">
                    {trade.entry_price} → {trade.exit_price}
                  </div>
                </div>
                <div className="metric-box">
                  <div className="k">净盈亏 / ROI</div>
                  <div className={`v ${pnlNum >= 0 ? "pos" : "neg"}`}>
                    {pnlNum >= 0 ? "+" : ""}
                    {pnlNum.toFixed(2)} U ({roi >= 0 ? "+" : ""}
                    {roi}%)
                  </div>
                </div>
              </div>
              <div className="muted mono ec-inspector-meta">
                窗口: {fmtTs(trade.window_start_ts)} ~ {fmtTs(trade.window_end_ts)} · 投入{" "}
                {trade.stake_usdt}U ({trade.shares}张) · 手续费 {trade.fee_usdt}U ·{" "}
                {trade.is_maker_entry ? "Maker 0%" : "Taker"}
              </div>
            </>
          ) : (
            <div className="muted" style={{ fontSize: 12, marginBottom: 6 }}>
              点击下方任意事件交易行，自动加载该 5m/15m 窗口的 1m 现货 K 线与开盘/结算标记。
            </div>
          )}
        </div>

        <div className="ec-window-host" id="ec-rev-window-chart">
          <div ref={containerRef} className="ec-chart-canvas" />
          {trade && loading && <div className="ec-chart-empty">加载 1m 现货 K 线中…</div>}
          {trade && !loading && errorMsg && (
            <div className="ec-chart-empty neg">加载 1m K 线失败: {errorMsg}</div>
          )}
          {trade && !loading && !errorMsg && bars.length === 0 && (
            <div className="ec-chart-empty">本地 event_1m 无该时间段 1m 现货 K 线缓存</div>
          )}
        </div>
      </div>
    </div>
  );
}
