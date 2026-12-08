# Benchmark de latence — german-credit, modèle v9

1000 appels par backend, après 10 appels de chauffe · x86_64 · Python 3.12.16

| Backend | P50 (ms) | P95 (ms) | P99 (ms) |
|---|---|---|---|
| sklearn_pipeline | 3.140 | 4.772 | 6.442 |
| onnx_python | 0.056 | 0.076 | 0.088 |
| onnx_batch_100 | 0.250 | 0.423 | 0.512 |

Accélération ONNX vs scikit-learn (P50, 1 ligne) : x55.7
