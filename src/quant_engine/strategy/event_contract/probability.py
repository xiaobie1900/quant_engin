"""Calibrated multi-model probability ensemble for 15m Event Contracts.

Pure-NumPy implementation (zero sklearn/scipy dependency) supporting:
  1. L2-regularized Logistic Regression (IRLS / Newton-Raphson)
  2. Regime-Gated Interaction Logistic Model (conditions momentum vs reversion on VR & HAR-RV)
  3. Regularized Gradient Boosted Decision Stumps/Trees (shallow depth=2 GBDT)
  4. Out-of-fold Platt Scaling or Pool-Adjacent-Violators (PAVA) Isotonic Calibration
"""

from dataclasses import dataclass
import math

import numpy as np


def _sigmoid(z: np.ndarray) -> np.ndarray:
    zc = np.clip(z, -20.0, 20.0)
    return 1.0 / (1.0 + np.exp(-zc))


def _logit(p: np.ndarray) -> np.ndarray:
    pc = np.clip(p, 1e-5, 1.0 - 1e-5)
    return np.log(pc / (1.0 - pc))


class _L2LogisticModel:
    """Fast Newton-Raphson / IRLS L2-regularized logistic regression."""

    def __init__(self, l2_reg: float = 15.0, max_iter: int = 18) -> None:
        self.l2_reg = l2_reg
        self.max_iter = max_iter
        self.weights: np.ndarray = np.zeros(1, dtype=np.float64)
        self.bias: float = 0.0

    def fit(
        self,
        X: np.ndarray,
        y: np.ndarray,
        *,
        sample_weight: np.ndarray | None = None,
        bias_l2_reg: float = 1e-4,
    ) -> "_L2LogisticModel":
        n, d = X.shape
        Xb = np.hstack([X, np.ones((n, 1), dtype=np.float64)])
        w = np.zeros(d + 1, dtype=np.float64)
        # Keep intercept unpenalized by default; callers may set large bias_l2_reg to center prior at 50/50
        reg = np.full(d + 1, self.l2_reg, dtype=np.float64)
        reg[-1] = bias_l2_reg

        if sample_weight is not None:
            sw = np.asarray(sample_weight, dtype=np.float64)
            sw_mean = float(np.mean(sw))
            if sw_mean > 1e-12:
                sw = sw / sw_mean
        else:
            sw = None

        for _ in range(self.max_iter):
            p = _sigmoid(Xb @ w)
            err = p - y if sw is None else sw * (p - y)
            grad = Xb.T @ err + reg * w
            s = np.maximum(p * (1.0 - p), 1e-6)
            if sw is not None:
                s = sw * s
            H = (Xb.T * s) @ Xb
            H[np.arange(d + 1), np.arange(d + 1)] += reg
            try:
                step = np.linalg.solve(H, grad)
            except np.linalg.LinAlgError:
                break
            w -= step
            if float(np.max(np.abs(step))) < 1e-5:
                break

        self.weights = w[:-1]
        self.bias = float(w[-1])
        return self

    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        return _sigmoid(X @ self.weights + self.bias)


@dataclass(slots=True)
class _TreeNode:
    feature_idx: int = -1
    threshold: float = 0.0
    value: float = 0.0
    left: "_TreeNode | None" = None
    right: "_TreeNode | None" = None


class _ShallowGBDTClassifier:
    """Pure-NumPy regularized depth-2 GBDT for binary log-loss."""

    def __init__(
        self,
        n_estimators: int = 35,
        learning_rate: float = 0.05,
        max_depth: int = 2,
        min_leaf: int = 40,
        l2_leaf: float = 12.0,
    ) -> None:
        self.n_estimators = n_estimators
        self.learning_rate = learning_rate
        self.max_depth = max_depth
        self.min_leaf = min_leaf
        self.l2_leaf = l2_leaf
        self.base_logit: float = 0.0
        self.trees: list[_TreeNode] = []

    def _fit_node(
        self,
        X: np.ndarray,
        g: np.ndarray,
        h: np.ndarray,
        quantiles: list[np.ndarray],
        depth: int,
    ) -> _TreeNode:
        sum_g = float(np.sum(g))
        sum_h = float(np.sum(h))
        leaf_val = -sum_g / (sum_h + self.l2_leaf)
        if depth >= self.max_depth or len(g) < 2 * self.min_leaf:
            return _TreeNode(value=leaf_val)

        parent_score = (sum_g * sum_g) / (sum_h + self.l2_leaf)
        best_gain = 1e-6
        best_feat = -1
        best_thr = 0.0

        n_feats = X.shape[1]
        n_samples = len(g)
        for f in range(n_feats):
            col = X[:, f]
            thrs = quantiles[f]
            if len(thrs) == 0:
                continue
            # Vectorized evaluation across all candidate thresholds for feature f
            masks = col[:, None] <= thrs[None, :]  # (N, Q)
            n_left = masks.sum(axis=0)
            valid = (n_left >= self.min_leaf) & ((n_samples - n_left) >= self.min_leaf)
            if not np.any(valid):
                continue
            gl = g @ masks
            hl = h @ masks
            gr = sum_g - gl
            hr = sum_h - hl
            gains = (gl * gl) / (hl + self.l2_leaf) + (gr * gr) / (hr + self.l2_leaf) - parent_score
            gains = np.where(valid, gains, -1.0)
            best_q = int(np.argmax(gains))
            if float(gains[best_q]) > best_gain:
                best_gain = float(gains[best_q])
                best_feat = f
                best_thr = float(thrs[best_q])

        if best_feat < 0:
            return _TreeNode(value=leaf_val)

        left_mask = X[:, best_feat] <= best_thr
        right_mask = ~left_mask
        return _TreeNode(
            feature_idx=best_feat,
            threshold=best_thr,
            value=leaf_val,
            left=self._fit_node(X[left_mask], g[left_mask], h[left_mask], quantiles, depth + 1),
            right=self._fit_node(X[right_mask], g[right_mask], h[right_mask], quantiles, depth + 1),
        )

    @staticmethod
    def _predict_tree(node: _TreeNode, X: np.ndarray) -> np.ndarray:
        if node.feature_idx < 0 or node.left is None or node.right is None:
            return np.full(len(X), node.value, dtype=np.float64)
        out = np.empty(len(X), dtype=np.float64)
        mask = X[:, node.feature_idx] <= node.threshold
        if np.any(mask):
            out[mask] = _ShallowGBDTClassifier._predict_tree(node.left, X[mask])
        if np.any(~mask):
            out[~mask] = _ShallowGBDTClassifier._predict_tree(node.right, X[~mask])
        return out

    def fit(self, X: np.ndarray, y: np.ndarray, *, center_bias: bool = False) -> "_ShallowGBDTClassifier":
        if center_bias:
            self.base_logit = 0.0
        else:
            y_mean = float(np.clip(np.mean(y), 0.05, 0.95))
            self.base_logit = math.log(y_mean / (1.0 - y_mean))
        logits = np.full(len(y), self.base_logit, dtype=np.float64)
        # Precompute 7 quantile candidate split thresholds per feature
        qs = [np.unique(np.quantile(X[:, f], [0.15, 0.30, 0.45, 0.55, 0.70, 0.85])) for f in range(X.shape[1])]
        self.trees = []
        for _ in range(self.n_estimators):
            p = _sigmoid(logits)
            g = p - y
            h = np.maximum(p * (1.0 - p), 1e-6)
            tree = self._fit_node(X, g, h, qs, depth=0)
            self.trees.append(tree)
            logits += self.learning_rate * self._predict_tree(tree, X)
        return self

    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        logits = np.full(len(X), self.base_logit, dtype=np.float64)
        for tree in self.trees:
            logits += self.learning_rate * self._predict_tree(tree, X)
        return _sigmoid(logits)


class _PlattCalibrator:
    """1D logistic Platt scaling: P_cal = sigmoid(a * logit(p_raw) + b)."""

    def __init__(self) -> None:
        self.a: float = 1.0
        self.b: float = 0.0

    def fit(
        self,
        p_raw: np.ndarray,
        y: np.ndarray,
        *,
        sample_weight: np.ndarray | None = None,
        center_bias: bool = False,
    ) -> "_PlattCalibrator":
        z = _logit(p_raw).reshape(-1, 1)
        model = _L2LogisticModel(l2_reg=2.0, max_iter=15).fit(
            z,
            y,
            sample_weight=sample_weight,
            bias_l2_reg=(1e5 if center_bias else 1e-4),
        )
        # Guard against sign inversion on noisy tiny validation slices
        self.a = float(np.clip(model.weights[0], 0.25, 2.5))
        self.b = 0.0 if center_bias else float(np.clip(model.bias, -0.35, 0.35))
        return self

    def transform(self, p_raw: np.ndarray) -> np.ndarray:
        return _sigmoid(self.a * _logit(p_raw) + self.b)


class _IsotonicCalibrator:
    """Pool-Adjacent-Violators Algorithm (PAVA) isotonic probability calibrator."""

    def __init__(self) -> None:
        self.x_knots: np.ndarray = np.array([0.0, 1.0], dtype=np.float64)
        self.y_knots: np.ndarray = np.array([0.0, 1.0], dtype=np.float64)

    def fit(self, p_raw: np.ndarray, y: np.ndarray) -> "_IsotonicCalibrator":
        order = np.argsort(p_raw)
        xs = p_raw[order]
        ys = y[order]
        # PAVA block merging
        blocks: list[list[float]] = []  # [sum_y, count, min_x, max_x]
        for xv, yv in zip(xs, ys):
            blocks.append([float(yv), 1.0, float(xv), float(xv)])
            while len(blocks) >= 2 and (blocks[-2][0] / blocks[-2][1]) > (blocks[-1][0] / blocks[-1][1]):
                b2 = blocks.pop()
                b1 = blocks[-1]
                b1[0] += b2[0]
                b1[1] += b2[1]
                b1[3] = b2[3]
        self.x_knots = np.array([0.5 * (b[2] + b[3]) for b in blocks], dtype=np.float64)
        self.y_knots = np.clip(np.array([b[0] / b[1] for b in blocks], dtype=np.float64), 0.02, 0.98)
        return self

    def transform(self, p_raw: np.ndarray) -> np.ndarray:
        return np.interp(p_raw, self.x_knots, self.y_knots)


@dataclass(frozen=True, slots=True)
class EnsemblePrediction:
    """Calibrated directional probability plus sub-model agreement score."""

    prob_up: float
    agreement: float  # Fraction [0.5, 1.0] measuring sub-model directional consensus
    sub_probs: tuple[float, float, float]


class EventProbabilityEnsemble:
    """Multi-model calibrated probability estimator with strict train/calibration separation."""

    def __init__(
        self,
        *,
        l2_reg: float = 15.0,
        gbdt_n_estimators: int = 35,
        gbdt_learning_rate: float = 0.05,
        gbdt_max_depth: int = 2,
        gbdt_min_leaf: int = 40,
        weight_logistic: float = 0.45,
        weight_gated: float = 0.30,
        weight_gbdt: float = 0.25,
        calibration_method: str = "platt",
        regime_col_indices: tuple[int, ...] = (),
        active_col_indices: list[int] | None = None,
    ) -> None:
        self.l2_reg = l2_reg
        self.gbdt_n_estimators = gbdt_n_estimators
        self.gbdt_learning_rate = gbdt_learning_rate
        self.gbdt_max_depth = gbdt_max_depth
        self.gbdt_min_leaf = gbdt_min_leaf
        w_sum = max(weight_logistic + weight_gated + weight_gbdt, 1e-6)
        self.w_log = weight_logistic / w_sum
        self.w_gated = weight_gated / w_sum
        self.w_gbdt = weight_gbdt / w_sum
        self.calibration_method = calibration_method
        self.regime_col_indices = regime_col_indices
        self.active_col_indices = active_col_indices

        self._mean: np.ndarray | None = None
        self._std: np.ndarray | None = None
        self._m_log: _L2LogisticModel | None = None
        self._m_gated: _L2LogisticModel | None = None
        self._m_gbdt: _ShallowGBDTClassifier | None = None
        self._calibrator: _PlattCalibrator | _IsotonicCalibrator | None = None

    def calibration_summary(self) -> str:
        """Compact human-readable calibration diagnostics for live/backtest telemetry."""
        if isinstance(self._calibrator, _PlattCalibrator):
            return f"platt(a={self._calibrator.a:.3f},b={self._calibrator.b:+.3f})"
        if isinstance(self._calibrator, _IsotonicCalibrator):
            return f"isotonic(knots={len(self._calibrator.x_knots)})"
        return "uncalibrated"

    def _standardize(self, X: np.ndarray, *, fit: bool = False) -> np.ndarray:
        if self.active_col_indices is not None:
            Xs = X[:, self.active_col_indices]
        else:
            Xs = X
        if fit:
            self._mean = np.mean(Xs, axis=0)
            self._std = np.maximum(np.std(Xs, axis=0), 1e-6)
        assert self._mean is not None and self._std is not None
        return np.clip((Xs - self._mean) / self._std, -5.0, 5.0)

    def _build_gated_features(self, Z: np.ndarray) -> np.ndarray:
        """Build regime-conditioned interaction matrix (Z * regime_cols) to separate trend vs reversion."""
        if not self.regime_col_indices:
            # Default: interact all standardized factors with their squared magnitude (nonlinear saturation)
            return np.hstack([Z, np.sign(Z) * np.minimum(Z * Z, 9.0)])
        valid_reg = [c for c in self.regime_col_indices if c < Z.shape[1]]
        if not valid_reg:
            return Z
        parts = [Z]
        for rc in valid_reg:
            gate = np.tanh(Z[:, rc : rc + 1])
            parts.append(Z * gate)
        return np.hstack(parts)

    def fit(
        self,
        X: np.ndarray,
        y: np.ndarray,
        *,
        sample_weight: np.ndarray | None = None,
        center_prior_bias: bool = False,
    ) -> "EventProbabilityEnsemble":
        """Fit all 3 base models on first 80% of training slice and calibrate strictly on last 20%."""
        # Exclude exact 0.50 ties from binary training
        valid = (y == 0.0) | (y == 1.0)
        Xv = X[valid]
        yv = y[valid]
        sw_v = np.asarray(sample_weight, dtype=np.float64)[valid] if sample_weight is not None else None
        if len(yv) < 80:
            self._m_log = None
            return self

        split = int(len(yv) * 0.80)
        # Small embargo gap of 2 windows between base fit and calibration fit
        cal_start = min(split + 2, len(yv) - 20)
        X_tr, y_tr = Xv[:split], yv[:split]
        X_cal, y_cal = Xv[cal_start:], yv[cal_start:]
        sw_tr = sw_v[:split] if sw_v is not None else None
        sw_cal = sw_v[cal_start:] if sw_v is not None else None

        Z_tr = self._standardize(X_tr, fit=True)
        Z_cal = self._standardize(X_cal, fit=False)
        bias_reg = max(self.l2_reg * 100.0, 1e5) if center_prior_bias else 1e-4

        self._m_log = (
            _L2LogisticModel(l2_reg=self.l2_reg).fit(Z_tr, y_tr, sample_weight=sw_tr, bias_l2_reg=bias_reg)
            if self.w_log > 0
            else None
        )
        self._m_gated = (
            _L2LogisticModel(l2_reg=self.l2_reg * 2.5).fit(
                self._build_gated_features(Z_tr), y_tr, sample_weight=sw_tr, bias_l2_reg=bias_reg
            )
            if self.w_gated > 0
            else None
        )
        self._m_gbdt = (
            _ShallowGBDTClassifier(
                n_estimators=self.gbdt_n_estimators,
                learning_rate=self.gbdt_learning_rate,
                max_depth=self.gbdt_max_depth,
                min_leaf=min(self.gbdt_min_leaf, max(10, len(y_tr) // 12)),
            ).fit(Z_tr, y_tr, center_bias=center_prior_bias)
            if self.w_gbdt > 0
            else None
        )

        raw_cal = self._blend_raw(Z_cal)
        if self.calibration_method == "platt" and len(y_cal) >= 20:
            self._calibrator = _PlattCalibrator().fit(
                raw_cal, y_cal, sample_weight=sw_cal, center_bias=center_prior_bias
            )
        elif self.calibration_method == "isotonic" and len(y_cal) >= 30:
            self._calibrator = _IsotonicCalibrator().fit(raw_cal, y_cal)
        else:
            self._calibrator = None
        return self

    def _sub_predictions(self, Z: np.ndarray) -> list[tuple[float, np.ndarray]]:
        out: list[tuple[float, np.ndarray]] = []
        if self._m_log is not None and self.w_log > 0:
            out.append((self.w_log, self._m_log.predict_proba(Z)))
        if self._m_gated is not None and self.w_gated > 0:
            out.append((self.w_gated, self._m_gated.predict_proba(self._build_gated_features(Z))))
        if self._m_gbdt is not None and self.w_gbdt > 0:
            out.append((self.w_gbdt, self._m_gbdt.predict_proba(Z)))
        return out

    def _blend_raw(self, Z: np.ndarray) -> np.ndarray:
        subs = self._sub_predictions(Z)
        if not subs:
            return np.full(len(Z), 0.5, dtype=np.float64)
        total_w = sum(w for w, _ in subs)
        blended_logit = sum(w * _logit(p) for w, p in subs) / max(total_w, 1e-9)
        return _sigmoid(blended_logit)

    def predict_batch(self, X: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Return (calibrated_prob_up, agreement_score) arrays for batch X."""
        n = len(X)
        if self._m_log is None and self._m_gated is None and self._m_gbdt is None:
            return np.full(n, 0.5, dtype=np.float64), np.full(n, 0.5, dtype=np.float64)
        Z = self._standardize(X, fit=False)
        subs = self._sub_predictions(Z)
        total_w = sum(w for w, _ in subs)
        raw = _sigmoid(sum(w * _logit(p) for w, p in subs) / max(total_w, 1e-9))
        cal = self._calibrator.transform(raw) if self._calibrator is not None else raw

        if len(subs) == 1:
            agreement = np.full(n, 1.0, dtype=np.float64)
        else:
            probs_stack = np.vstack([p for _, p in subs])
            side = np.where(cal >= 0.5, 1.0, -1.0)
            votes = np.mean((np.where(probs_stack >= 0.5, 1.0, -1.0) == side).astype(np.float64), axis=0)
            spread = np.std(probs_stack, axis=0)
            agreement = np.clip(votes - 1.5 * spread, 0.0, 1.0)
        return np.clip(cal, 0.02, 0.98), agreement

    def predict_one(self, x: np.ndarray) -> EnsemblePrediction:
        probs, aggs = self.predict_batch(x.reshape(1, -1))
        if self._m_log is None and self._m_gated is None and self._m_gbdt is None:
            return EnsemblePrediction(prob_up=0.5, agreement=0.5, sub_probs=(0.5, 0.5, 0.5))
        Z = self._standardize(x.reshape(1, -1), fit=False)
        s1 = float(self._m_log.predict_proba(Z)[0]) if self._m_log is not None else 0.5
        s2 = float(self._m_gated.predict_proba(self._build_gated_features(Z))[0]) if self._m_gated is not None else 0.5
        s3 = float(self._m_gbdt.predict_proba(Z)[0]) if self._m_gbdt is not None else 0.5
        return EnsemblePrediction(prob_up=float(probs[0]), agreement=float(aggs[0]), sub_probs=(s1, s2, s3))
