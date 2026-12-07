# Outlet ratings used by newsdesk

newsdesk looks up every outlet's domain in these two published datasets. They are
kept here unchanged except for dropping columns the app does not use.

## Reliability: `lin2023_domain_quality.csv`

Lin, H., Lasser, J., Lewandowsky, S., Cole, R., Gully, A., Rand, D. G., & Pennycook, G. (2023).
*High level of correspondence across different news domain quality rating sets.*
PNAS Nexus 2(9), pgad286. https://doi.org/10.1093/pnasnexus/pgad286
Data: https://github.com/hauselin/domain-quality-ratings (`data/domain_ratings.csv`). Licence: CC BY 4.0.

- `pc1`: aggregate quality score, 0 (lowest) to 1 (highest), the first principal component of
  16 rating sets from 6 sources: NewsGuard, Media Bias/Fact Check, Ad Fontes Media,
  professional fact-checkers, Lasser et al. (2022), and the Iffy index. 11,520 domains, rated 2022.
- Missing ratings were **imputed** from the raters that did cover a domain, so a site rated by
  only one source gets a score estimated from that one source. Non-US outlets are covered
  less, and some carry identical imputed scores.
- `afm_unbias`, `mbfc_unbias`: Ad Fontes / MBFC bias ratings recoded by the authors as
  "unbiasedness" (1 = least biased). They measure how slanted, not which direction.
- The authors note the scores rate a whole domain, not each article.

## Political lean: `robertson2018_audience_lean.csv`

Robertson, R. E., Jiang, S., Joseph, K., Friedland, L., Lazer, D., & Wilson, C. (2018).
*Auditing partisan audience bias within Google Search.* Proc. ACM Hum.-Comput. Interact. 2(CSCW), 148.
https://doi.org/10.1145/3274417. Data via https://github.com/James-ZYM/domains (`data/bias_scores`).
The authors provide the scores "for research purposes only".

- `score`: from -1 (shared only by Democrats) to +1 (shared only by Republicans), based on how
  ~500,000 US Twitter users with known party registration shared each domain (2017).
  It measures the **US audience** of a site, not its content. For non-US outlets it says which
  US partisans share them, not where they sit in their own country's politics.
- `allsides_score`: AllSides' 2018 rating on the same scale (-1 left … +1 right), where available.

## Bands shown in the app

The words newsdesk shows next to the numbers are newsdesk's own bands, not the authors':
reliability ≥ 0.85 very high, ≥ 0.70 high, ≥ 0.50 mixed, ≥ 0.30 low, below that very low;
lean within ±0.2 centre, ±0.2–0.6 lean left/right, beyond ±0.6 left/right.
