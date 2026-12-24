# CarbonKylin theoretical calculation agent

[Download the review package (ZIP, version 0.1.0)](./CarbonKylin-DFTB-BO-0.1.0.zip?raw=true)

The package includes the monomer screening [source code](../prototype/src/dftb_bo/), a local replay adapter, an English guide and synthetic tests. It covers Bayesian optimization, molecular structure preparation, DFTB job management and force–strain curve validation.

Extract the ZIP, enter its top-level directory and run `python -B verify.py` in an environment with the dependencies listed in the package. The 58 offline checks include a synthetic BO → DFTB replay → BO sequence. No solver or cluster account is required for the checks. Reproducing the original numerical results requires separate scientific inputs and DFTB parameter files.

Source revision [eac7d9a](https://github.com/huangchaomin167-dot/CarbonKylin2.0/tree/eac7d9a8fed923c30ea61be9d43589dfc33755f0/prototype) · ZIP SHA-256

```text
ad6f744ef1719e614b2f1a7937ca72add3bbe7754969caeca22daf503b3a727c
```
