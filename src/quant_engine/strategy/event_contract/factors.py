"""Strictly causal 16-factor feature extraction for 15m crypto Event Contracts (Gen-2).

Every factor at 1m bar index `i` depends EXCLUSIVELY on bars `<= i` (zero lookahead).
Empirically validated across 4 orthogonal economic clusters:
  - Cluster A (F01-F05): Perp-Spot cross-venue price discovery & 60s TWAP lead-lag basis
  - Cluster B (F06-F11): Multi-horizon 15m/30m/60m mean-reversion, EMA ribbon, VWAP, BB-KC squeeze
  - Cluster C (F12-F14): Real exchange taker orderflow spread, whale climax shock, Connors RSI
  - Cluster D (F15-F16): Volatility HAR-RV/VR regime gate & causal Lorentzian distance k-NN
"""

from collections import deque
from dataclasses import dataclass
import math

import numpy as np

from quant_engine.strategy.event_contract.config import ALL_EVENT_FACTORS


def _ema(arr: np.ndarray, span: int) -> np.ndarray:
    """Causal exponential moving average."""
    n = len(arr)
    out = np.empty(n, dtype=np.float64)
    if n == 0:
        return out
    alpha = 2.0 / (span + 1.0)
    one_m = 1.0 - alpha
    out[0] = arr[0]
    for i in range(1, n):
        out[i] = alpha * arr[i] + one_m * out[i - 1]
    return out


def _rolling_sum(arr: np.ndarray, window: int) -> np.ndarray:
    """Causal rolling sum using prefix sums."""
    n = len(arr)
    cs = np.empty(n + 1, dtype=np.float64)
    cs[0] = 0.0
    np.cumsum(arr, out=cs[1:])
    if window <= 1:
        return arr.copy()
    out = np.empty(n, dtype=np.float64)
    out[:window] = cs[1 : window + 1]
    out[window:] = cs[window + 1 :] - cs[1 : n - window + 1]
    return out


def _rolling_mean(arr: np.ndarray, window: int) -> np.ndarray:
    n = len(arr)
    s = _rolling_sum(arr, window)
    denom = np.minimum(np.arange(1, n + 1, dtype=np.float64), float(window))
    return s / denom


def _rolling_std(arr: np.ndarray, window: int, eps: float = 1e-12) -> np.ndarray:
    mean = _rolling_mean(arr, window)
    mean_sq = _rolling_mean(arr * arr, window)
    var = np.maximum(mean_sq - mean * mean, 0.0)
    return np.sqrt(var + eps)


def _rolling_zscore(arr: np.ndarray, window: int, clip: float = 4.5) -> np.ndarray:
    mean = _rolling_mean(arr, window)
    std = _rolling_std(arr, window, eps=1e-12)
    return np.clip((arr - mean) / std, -clip, clip)


def _rolling_max(arr: np.ndarray, window: int) -> np.ndarray:
    """Causal rolling max over past `window` elements (inclusive of current)."""
    n = len(arr)
    out = np.empty(n, dtype=np.float64)
    dq: deque[int] = deque()
    for i in range(n):
        v = arr[i]
        while dq and arr[dq[-1]] <= v:
            dq.pop()
        dq.append(i)
        if dq[0] <= i - window:
            dq.popleft()
        out[i] = arr[dq[0]]
    return out


def _rolling_min(arr: np.ndarray, window: int) -> np.ndarray:
    return -_rolling_max(-arr, window)


def _rsi(close: np.ndarray, period: int) -> np.ndarray:
    """Causal Wilder-style RSI normalized to [-1, +1] around 50."""
    n = len(close)
    diff = np.zeros(n, dtype=np.float64)
    diff[1:] = np.diff(close)
    gain = np.maximum(diff, 0.0)
    loss = np.maximum(-diff, 0.0)
    avg_gain = _ema(gain, period * 2 - 1)
    avg_loss = _ema(loss, period * 2 - 1)
    rs = avg_gain / (avg_loss + 1e-12)
    rsi_0_100 = 100.0 - (100.0 / (1.0 + rs))
    return (rsi_0_100 - 50.0) / 50.0


def norm_cdf(x: float) -> float:
    """Standard normal cumulative distribution function Φ(x)."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


@dataclass(slots=True)
class EventFactorDataset:
    """Aligned 1m base arrays + fixed-window index table + strictly causal factor matrix."""

    symbol: str
    window_minutes: int
    ts_open: np.ndarray
    spot_open: np.ndarray
    spot_high: np.ndarray
    spot_low: np.ndarray
    spot_close: np.ndarray
    spot_vol: np.ndarray
    spot_taker_buy_vol: np.ndarray
    spot_ohlc4: np.ndarray
    perp_close: np.ndarray
    perp_vol: np.ndarray
    perp_taker_buy_vol: np.ndarray
    sigma_1m: np.ndarray
    factor_names: tuple[str, ...]
    bar_factors: np.ndarray
    window_start_indices: np.ndarray
    window_start_ts: np.ndarray
    window_end_ts: np.ndarray
    y_up_spot: np.ndarray
    y_up_twap: np.ndarray
    strike_spot: np.ndarray
    strike_twap: np.ndarray


class EventFactorExtractor:
    """Computes the 4-cluster 16-factor feature space with strict causality guarantees."""

    FACTOR_NAMES: tuple[str, ...] = ALL_EVENT_FACTORS

    def build_dataset(
        self,
        symbol: str,
        spot_data: dict[str, np.ndarray],
        perp_data: dict[str, np.ndarray] | None = None,
        *,
        window_minutes: int = 15,
        knn_lookback_windows: int = 480,
        knn_k: int = 25,
    ) -> EventFactorDataset:
        """Align 1m Spot + Perp arrays and compute all causal factors for `window_minutes` (5m/15m)."""
        ts_spot = spot_data["ts_open"].astype(np.int64)
        n = len(ts_spot)
        if n < 300:
            raise ValueError(f"Insufficient 1m bars for {symbol}: {n}")

        s_open = spot_data["open"].astype(np.float64)
        s_high = spot_data["high"].astype(np.float64)
        s_low = spot_data["low"].astype(np.float64)
        s_close = spot_data["close"].astype(np.float64)
        s_vol = spot_data["volume"].astype(np.float64)
        s_qvol = spot_data["quote_volume"].astype(np.float64)
        s_trades = np.maximum(spot_data["trade_count"].astype(np.float64), 1.0)
        s_tbuy = spot_data["taker_buy_base_vol"].astype(np.float64)
        s_ohlc4 = 0.25 * (s_open + s_high + s_low + s_close)

        # Align Perp series onto exact Spot 1m timestamps (strictly causal)
        if perp_data and len(perp_data.get("ts_open", [])) > 0:
            p_ts = perp_data["ts_open"].astype(np.int64)
            p_map = {int(t): idx for idx, t in enumerate(p_ts)}
            p_close = s_close.copy()
            p_vol = s_vol.copy()
            p_tbuy = s_tbuy.copy()
            p_raw_c = perp_data["close"].astype(np.float64)
            p_raw_v = perp_data["volume"].astype(np.float64)
            p_raw_tb = perp_data["taker_buy_base_vol"].astype(np.float64)
            for i, t in enumerate(ts_spot):
                j = p_map.get(int(t))
                if j is not None:
                    p_close[i] = p_raw_c[j]
                    p_vol[i] = p_raw_v[j]
                    p_tbuy[i] = p_raw_tb[j]
        else:
            p_close = s_close.copy()
            p_vol = s_vol.copy()
            p_tbuy = s_tbuy.copy()

        # Core 1m returns and causal realized volatility
        log_sc = np.log(np.maximum(s_close, 1e-12))
        log_pc = np.log(np.maximum(p_close, 1e-12))
        ret_1m = np.zeros(n, dtype=np.float64)
        ret_1m[1:] = np.diff(log_sc)

        rv_5m = np.sqrt(_rolling_mean(ret_1m * ret_1m, 5) + 1e-12)
        rv_15m = np.sqrt(_rolling_mean(ret_1m * ret_1m, 15) + 1e-12)
        rv_60m = np.sqrt(_rolling_mean(ret_1m * ret_1m, 60) + 1e-12)
        rv_240m = np.sqrt(_rolling_mean(ret_1m * ret_1m, 240) + 1e-12)
        sigma_1m = np.maximum(0.45 * rv_15m + 0.35 * rv_60m + 0.20 * rv_240m, 1e-5)

        factors = np.zeros((n, len(self.FACTOR_NAMES)), dtype=np.float64)

        # --- CLUSTER A: Cross-Venue Perp-Spot Price Discovery & TWAP Basis ---
        # F01: 60s TWAP-Spot lead-lag basis
        twap_gap = np.log(np.maximum(s_close, 1e-12) / np.maximum(s_ohlc4, 1e-12))
        factors[:, 0] = np.clip(twap_gap / (sigma_1m + 1e-8), -4.0, 4.0)

        # Basis in bps: (Perp - Spot) / Spot * 10000
        basis_bps = (p_close - s_close) / np.maximum(s_close, 1e-12) * 1e4
        # F02: 60m Perp-Spot Basis Z-Score
        factors[:, 1] = _rolling_zscore(basis_bps, 60, clip=4.5)
        # F03: 240m Perp-Spot Basis Z-Score
        factors[:, 2] = _rolling_zscore(basis_bps, 240, clip=4.5)
        # F04: 3m Perp-Spot Basis Velocity (sudden futures lead right before 15m boundary)
        basis_d3 = np.zeros(n, dtype=np.float64)
        basis_d3[3:] = basis_bps[3:] - basis_bps[:-3]
        factors[:, 3] = _rolling_zscore(basis_d3, 120, clip=4.5)
        # F05: 5m Perp minus Spot return lead-lag
        p_r5 = np.zeros(n, dtype=np.float64)
        s_r5 = np.zeros(n, dtype=np.float64)
        p_r5[5:] = log_pc[5:] - log_pc[:-5]
        s_r5[5:] = log_sc[5:] - log_sc[:-5]
        factors[:, 4] = _rolling_zscore(p_r5 - s_r5, 120, clip=4.5)

        # --- CLUSTER B: Multi-Horizon 15m/30m/60m Mean-Reversion & Channel Exhaustion ---
        for col_i, horizon in ((5, 15), (6, 30), (7, 60)):
            rk = np.zeros(n, dtype=np.float64)
            rk[horizon:] = log_sc[horizon:] - log_sc[:-horizon]
            factors[:, col_i] = np.clip(rk / (sigma_1m * math.sqrt(float(horizon)) + 1e-8), -4.5, 4.5)

        # F09: Multi-TF EMA Ribbon Alignment (5m, 15m, 60m, 240m)
        tr = np.maximum(
            s_high - s_low,
            np.maximum(
                np.abs(s_high - np.roll(s_close, 1)),
                np.abs(s_low - np.roll(s_close, 1)),
            ),
        )
        tr[0] = s_high[0] - s_low[0]
        atr20 = _rolling_mean(tr, 20)
        ema_5 = _ema(s_close, 5)
        ema_15 = _ema(s_close, 15)
        ema_60 = _ema(s_close, 60)
        ema_240 = _ema(s_close, 240)
        rib = (
            np.tanh((ema_5 - ema_15) / (atr20 * 1.5 + 1e-12))
            + np.tanh((ema_15 - ema_60) / (atr20 * 3.0 + 1e-12))
            + np.tanh((ema_60 - ema_240) / (atr20 * 6.0 + 1e-12))
        ) / 3.0
        factors[:, 8] = np.clip(rib * 2.5, -4.0, 4.0)

        # F10: Rolling 4h Anchored VWAP Sigma Deviation
        ma20 = _rolling_mean(s_close, 20)
        std20 = _rolling_std(s_close, 20)
        tp = (s_high + s_low + s_close) / 3.0
        vwap_240 = _rolling_sum(tp * s_vol, 240) / (_rolling_sum(s_vol, 240) + 1e-12)
        factors[:, 9] = np.clip((s_close - vwap_240) / (std20 * math.sqrt(12.0) + 1e-12), -4.5, 4.5)

        # F11: Bollinger-Keltner Volatility Squeeze Momentum
        squeeze_ratio = (4.0 * std20) / (3.0 * atr20 + 1e-12)
        squeeze_boost = np.where(squeeze_ratio < 1.05, 1.5, 0.7)
        mid_donchian = 0.5 * (_rolling_max(s_high, 20) + _rolling_min(s_low, 20))
        sq_mom = (s_close - 0.5 * (mid_donchian + ma20)) / (atr20 + 1e-12)
        factors[:, 10] = np.clip(sq_mom * squeeze_boost, -4.5, 4.5)

        # --- CLUSTER C: True Exchange Orderflow, Whale Climax & Short-Term Exhaustion ---
        # F12: Perp minus Spot True Taker OFI Spread (5m & 15m blended)
        s_ofi = (2.0 * s_tbuy - s_vol) / (s_vol + 1e-9)
        p_ofi = (2.0 * p_tbuy - p_vol) / (p_vol + 1e-9)
        ofi_diff = p_ofi - s_ofi
        factors[:, 11] = np.clip(
            0.55 * _rolling_zscore(_rolling_mean(ofi_diff, 5), 120, 4.0)
            + 0.45 * _rolling_zscore(_rolling_mean(ofi_diff, 15), 120, 4.0),
            -4.5,
            4.5,
        )

        # F13: Signed Whale Trade Size Climax Shock
        avg_trade_usd = s_qvol / s_trades
        whale_z = _rolling_zscore(np.log1p(avg_trade_usd), 120, 4.0)
        bar_dir = np.tanh(ret_1m / (sigma_1m + 1e-8))
        factors[:, 12] = np.clip(np.maximum(whale_z, 0.0) * bar_dir, -4.0, 4.0)

        # F14: Connors-style Ultra-Short RSI + Streak Exhaustion
        rsi3 = _rsi(s_close, 3)
        rsi14 = _rsi(s_close, 14)
        streak = np.zeros(n, dtype=np.float64)
        for i in range(1, n):
            if s_close[i] > s_close[i - 1]:
                streak[i] = streak[i - 1] + 1.0 if streak[i - 1] > 0 else 1.0
            elif s_close[i] < s_close[i - 1]:
                streak[i] = streak[i - 1] - 1.0 if streak[i - 1] < 0 else -1.0
        factors[:, 13] = np.clip(1.6 * (0.45 * rsi3 + 0.25 * rsi14 + 0.30 * np.tanh(streak / 4.0)), -4.0, 4.0)

        # --- CLUSTER D: Volatility Regime Gate & Causal Lorentzian k-NN ---
        # F15: Blended HAR-RV expansion + Variance Ratio regime indicator
        har_z = _rolling_zscore(np.log((rv_5m + 1e-8) / (rv_60m + 1e-8)), 120, 3.5)
        var_1m = _rolling_mean(ret_1m * ret_1m, 60) + 1e-12
        diff_5m = np.zeros(n, dtype=np.float64)
        diff_5m[5:] = log_sc[5:] - log_sc[:-5]
        var_5m = _rolling_mean(diff_5m * diff_5m, 60)
        var_5m[:5] = var_1m[:5] * 5.0
        vr_log = np.clip(np.log(np.maximum(var_5m / (5.0 * var_1m), 0.1)), -3.0, 3.0)
        factors[:, 14] = np.clip(0.55 * har_z + 0.45 * vr_log, -3.5, 3.5)

        # F17: 1m Perp-Spot Basis Jump Shock (captures last-60s futures lead before 15m mark)
        basis_d1 = np.zeros(n, dtype=np.float64)
        basis_d1[1:] = np.diff(basis_bps)
        factors[:, 16] = _rolling_zscore(basis_d1, 120, clip=4.5)

        # F18-F20 default to single-asset causal fallbacks; populated cross-sectionally by enrich_cross_asset_factors()
        factors[:, 17] = factors[:, 6]  # fallback: own 30m MR
        factors[:, 18] = 0.0  # fallback: zero idiosyncratic spread when single symbol
        ret_3m_norm = np.zeros(n, dtype=np.float64)
        ret_3m_norm[3:] = np.clip((log_sc[3:] - log_sc[:-3]) / (sigma_1m[3:] * math.sqrt(3.0) + 1e-8), -4.5, 4.5)
        factors[:, 19] = np.clip(0.55 * factors[:, 1] - 0.45 * ret_3m_norm, -4.5, 4.5)

        # Build complete fixed-clock window table (e.g. :00/:05/:10 for 5m, :00/:15/:30/:45 for 15m)
        w_min = max(1, int(window_minutes))
        w_ms = w_min * 60_000
        w_indices: list[int] = []
        for idx in range(250, n - w_min):
            if ts_spot[idx] % w_ms == 0:
                if (
                    ts_spot[idx + w_min - 1] - ts_spot[idx] == (w_min - 1) * 60_000
                    and ts_spot[idx] - ts_spot[idx - 1] == 60_000
                ):
                    w_indices.append(idx)

        w_arr = np.array(w_indices, dtype=np.int64)
        w_start_ts = ts_spot[w_arr]
        w_end_ts = w_start_ts + w_ms

        strike_spot = s_close[w_arr - 1]
        end_spot = s_close[w_arr + w_min - 1]
        y_up_spot = np.where(end_spot > strike_spot, 1.0, np.where(end_spot < strike_spot, 0.0, 0.5))

        strike_twap = s_ohlc4[w_arr - 1]
        end_twap = s_ohlc4[w_arr + w_min - 1]
        y_up_twap = np.where(end_twap >= strike_twap, 1.0, 0.0)

        # F16: Strictly causal Lorentzian k-NN Analog Probability on strongest orthogonal subset
        if len(w_arr) > knn_k + 5:
            knn_cols = [1, 3, 5, 6, 8, 9, 11, 13]
            w_feat_sub = factors[w_arr - 1][:, knn_cols]
            knn_probs = self._compute_causal_lorentzian_knn(
                w_feat_sub,
                y_up_spot,
                lookback=knn_lookback_windows,
                k=knn_k,
            )
            for wi, idx_m0 in enumerate(w_arr):
                factors[idx_m0 - 1, 15] = np.clip((knn_probs[wi] - 0.5) * 6.0, -3.0, 3.0)

            # Live inference parity: `w_arr` only covers historical completed windows (`idx < n - w_min`),
            # so the trailing bar right before an upcoming window boundary (`ts_open + 60s == next_boundary`)
            # would otherwise stay 0.0. Populate it using the exact same strictly-past slice
            # (`window_start_ts <= next_boundary - 2 * w_ms`) as backtest's `hi = w - 1`.
            next_boundary_ts = int(ts_spot[n - 1]) + 60_000
            if n > 250 and next_boundary_ts % w_ms == 0:
                cutoff_start_ts = next_boundary_ts - 2 * w_ms
                hi = int(np.searchsorted(w_start_ts, cutoff_start_ts, side="right"))
                lo = max(0, hi - knn_lookback_windows)
                if hi - lo >= knn_k:
                    hist_x = w_feat_sub[lo:hi]
                    hist_y = y_up_spot[lo:hi]
                    query_x = factors[n - 1, knn_cols]
                    dist = np.log1p(np.abs(hist_x - query_x)).sum(axis=1)
                    nn_idx = np.argpartition(dist, knn_k)[:knn_k]
                    weights = 1.0 / (dist[nn_idx] + 0.5)
                    p_live_knn = float(np.sum(weights * hist_y[nn_idx]) / np.sum(weights))
                    factors[n - 1, 15] = float(np.clip((p_live_knn - 0.5) * 6.0, -3.0, 3.0))

        return EventFactorDataset(
            symbol=symbol.upper(),
            window_minutes=w_min,
            ts_open=ts_spot,
            spot_open=s_open,
            spot_high=s_high,
            spot_low=s_low,
            spot_close=s_close,
            spot_vol=s_vol,
            spot_taker_buy_vol=s_tbuy,
            spot_ohlc4=s_ohlc4,
            perp_close=p_close,
            perp_vol=p_vol,
            perp_taker_buy_vol=p_tbuy,
            sigma_1m=sigma_1m,
            factor_names=self.FACTOR_NAMES,
            bar_factors=factors,
            window_start_indices=w_arr,
            window_start_ts=w_start_ts,
            window_end_ts=w_end_ts,
            y_up_spot=y_up_spot,
            y_up_twap=y_up_twap,
            strike_spot=strike_spot,
            strike_twap=strike_twap,
        )

    @staticmethod
    def _compute_causal_lorentzian_knn(
        features: np.ndarray,
        labels: np.ndarray,
        *,
        lookback: int = 480,
        k: int = 25,
    ) -> np.ndarray:
        """Vectorized strictly causal Lorentzian distance k-NN probability over past settled windows."""
        n_w = len(labels)
        probs = np.full(n_w, 0.5, dtype=np.float64)
        for w in range(k + 2, n_w):
            lo = max(0, w - 1 - lookback)
            hi = w - 1  # Strictly past settled windows
            if hi - lo < k:
                continue
            hist_x = features[lo:hi]
            hist_y = labels[lo:hi]
            dist = np.log1p(np.abs(hist_x - features[w])).sum(axis=1)
            nn_idx = np.argpartition(dist, k)[:k]
            weights = 1.0 / (dist[nn_idx] + 0.5)
            probs[w] = float(np.sum(weights * hist_y[nn_idx]) / np.sum(weights))
        return probs

    @staticmethod
    def enrich_cross_asset_factors(datasets: dict[str, EventFactorDataset]) -> None:
        """Populate strictly causal cross-asset factors F18, F19, F20 across synchronized symbols.

        For every 1m timestamp `t`, computes:
          - F18: Equal-weighted cross-market 30m mean-reversion consensus at `t`
          - F19: Idiosyncratic 30m return residual (own F07 - market F18) at `t`
          - F20: BTC lead-lag composite (BTC 60m basis Z-score minus BTC 3m return exhaustion) at `t`
        Zero lookahead: only contemporaneous closed 1m bars at exact timestamp `t` are read.
        """
        if len(datasets) < 2:
            return
        syms = sorted(datasets.keys())
        # Map ts_open -> index for each symbol
        ts_maps = {s: {int(t): idx for idx, t in enumerate(datasets[s].ts_open)} for s in syms}
        common_ts = sorted(set.intersection(*(set(m.keys()) for m in ts_maps.values())))
        if not common_ts:
            return

        n_c = len(common_ts)
        n_s = len(syms)
        idx_mat = np.empty((n_c, n_s), dtype=np.int64)
        mr30_mat = np.empty((n_c, n_s), dtype=np.float64)
        for j, s in enumerate(syms):
            m = ts_maps[s]
            ds = datasets[s]
            idxs = np.array([m[t] for t in common_ts], dtype=np.int64)
            idx_mat[:, j] = idxs
            mr30_mat[:, j] = ds.bar_factors[idxs, 6]

        mkt_mr30 = np.mean(mr30_mat, axis=1)

        # BTC lead factor (fallback to equal-weighted market basis if BTCUSDT not in universe)
        if "BTCUSDT" in datasets:
            btc_j = syms.index("BTCUSDT")
            btc_ds = datasets["BTCUSDT"]
            btc_idxs = idx_mat[:, btc_j]
            btc_basis = btc_ds.bar_factors[btc_idxs, 1]
            btc_log = np.log(np.maximum(btc_ds.spot_close, 1e-12))
            btc_r3_all = np.zeros(len(btc_log), dtype=np.float64)
            btc_r3_all[3:] = np.clip(
                (btc_log[3:] - btc_log[:-3]) / (btc_ds.sigma_1m[3:] * math.sqrt(3.0) + 1e-8),
                -4.5,
                4.5,
            )
            btc_lead = np.clip(0.60 * btc_basis - 0.40 * btc_r3_all[btc_idxs], -4.5, 4.5)
        else:
            basis_mat = np.column_stack([datasets[s].bar_factors[idx_mat[:, j], 1] for j, s in enumerate(syms)])
            btc_lead = np.clip(np.mean(basis_mat, axis=1), -4.5, 4.5)

        for j, s in enumerate(syms):
            ds = datasets[s]
            idxs = idx_mat[:, j]
            ds.bar_factors[idxs, 17] = np.clip(mkt_mr30, -4.5, 4.5)
            ds.bar_factors[idxs, 18] = np.clip(mr30_mat[:, j] - mkt_mr30, -4.5, 4.5)
            ds.bar_factors[idxs, 19] = btc_lead

    @staticmethod
    def bsm_fair_prob_up(
        current_spot: float,
        strike_price: float,
        sigma_1m: float,
        minutes_remaining: float,
    ) -> float:
        """Risk-neutral BSM digital option fair probability P(S_T >= K) with τ = minutes_remaining."""
        if minutes_remaining <= 0.0:
            if current_spot > strike_price:
                return 0.99
            if current_spot < strike_price:
                return 0.01
            return 0.50
        denom = max(sigma_1m, 1e-6) * math.sqrt(minutes_remaining)
        d2 = math.log(max(current_spot, 1e-12) / max(strike_price, 1e-12)) / denom
        return min(max(norm_cdf(d2), 0.01), 0.99)
