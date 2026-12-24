"""Experimental RF tree-sample hypervolume acquisition for historical replay.

Paired trees from the two independently fitted forests share a seed, but their
predictions are only heuristic samples; tree spread is not a calibrated posterior.
Like the legacy strategy, this scores candidates individually, not joint batches.
"""

import hashlib
import json
from pathlib import Path

import numpy as np
import rdkit
import sklearn

from .bo import BOTool
from .gp_bo import sample_hvi


class RFMonteCarloHVITool(BOTool):
    """Keep the legacy RF fit and replace only predicted-mean HVI scoring."""

    @property
    def metadata(self) -> dict:
        return {
            "protocol": "paired-rf-tree-mc-hvi-v1",
            "surrogate": "two independent 100-tree sklearn RandomForestRegressor models",
            "features": "1037 molecular features from existing molecular_features",
            "preprocessing": "legacy observed-only StandardScaler and per-target MinMaxScaler",
            "sampling": "pair matching tree indices from same-seeded objective forests",
            "acquisition": "mean individual hypervolume improvement across tree predictions",
            "batch": "top-k individual scores; not joint qEHVI",
            "objectives": "maximize peak_force and strain",
            "uncertainty_warning": "tree spread is a heuristic and is not calibrated",
            "sklearn_version": sklearn.__version__,
            "numpy_version": np.__version__,
            "rdkit_version": rdkit.__version__,
            "implementation_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "legacy_implementation_sha256": hashlib.sha256(
                Path(__file__).with_name("bo.py").read_bytes()).hexdigest(),
            "hvi_implementation_sha256": hashlib.sha256(
                Path(__file__).with_name("gp_bo.py").read_bytes()).hexdigest(),
        }

    @property
    def identity_key(self) -> str:
        encoded = json.dumps(self.metadata, sort_keys=True, separators=(",", ":")).encode()
        return "rf-mc-hvi:" + hashlib.sha256(encoded).hexdigest()

    def _candidate_scores(self, points, means, models, target_scalers,
                          prediction_features, reference):
        if len(models) != 2 or len(target_scalers) != 2:
            raise ValueError("RF acquisition requires two objective models")
        draws = []
        for model, scaler in zip(models, target_scalers):
            tree_predictions = np.column_stack(
                [tree.predict(prediction_features) for tree in model.estimators_]
            )
            original_scale = scaler.inverse_transform(tree_predictions.reshape(-1, 1))
            draws.append(original_scale.reshape(tree_predictions.shape))
        if draws[0].shape != draws[1].shape:
            raise ValueError("RF objective forests must have matching tree counts")
        paired_samples = np.stack(draws, axis=-1)
        return sample_hvi(paired_samples, points, reference).mean(axis=1).tolist()
