# CAPTCHA benchmark

- accuracy: **100.0%** (26/26)
- false positives: **0**; false negatives: **0**
- median status latency: **25.0 ms**; p95: **26.0 ms**
- median structured-status tokens: **70.0** (positive 80.0, negative 50.0); median full agent-output tokens: **133.0** (positive 170.5, negative 91.5)
- budgets: **pass** (median_status_ms<=80.0, positive_status_tokens<=90, negative_status_tokens<=60, positive_output_tokens<=180, negative_output_tokens<=120, clearing_fixture_ms<=1500.0, ordinary_wait_fastfail_ms<=1500.0)

| case | expected | actual | correct | median ms | status tok | output tok | note |
| --- | --- | --- | --- | ---: | ---: | ---: | --- |
| recaptcha_checkbox | recaptcha | recaptcha/unsolved | yes | 25.6 | 80 | 171 |  |
| recaptcha_solved | recaptcha | recaptcha/solved | yes | 24.6 | 62 | 104 |  |
| hcaptcha_checkbox | hcaptcha | hcaptcha/unsolved | yes | 25.2 | 80 | 174 |  |
| hcaptcha_solved | hcaptcha | hcaptcha/solved | yes | 22.8 | 62 | 108 |  |
| turnstile_widget | cloudflare_turnstile | cloudflare_turnstile/unsolved | yes | 26.2 | 84 | 179 |  |
| turnstile_solved | cloudflare_turnstile | cloudflare_turnstile/solved | yes | 26.0 | 66 | 108 |  |
| arkose_widget | funcaptcha | funcaptcha/unsolved | yes | 25.0 | 80 | 175 |  |
| geetest_widget | geetest | geetest/unsolved | yes | 25.1 | 80 | 170 |  |
| friendly_captcha | friendly_captcha | friendly_captcha/unsolved | yes | 25.1 | 81 | 158 |  |
| mtcaptcha | mtcaptcha | mtcaptcha/unsolved | yes | 24.7 | 79 | 171 |  |
| datadome | datadome | datadome/unsolved | yes | 24.7 | 82 | 173 |  |
| aws_waf | aws_waf | aws_waf/unsolved | yes | 25.1 | 80 | 171 |  |
| generic_iframe | captcha_widget | captcha_widget/unsolved | yes | 25.4 | 79 | 170 |  |
| custom_image_captcha | captcha_widget | captcha_widget/unsolved | yes | 24.9 | 80 | 171 |  |
| captcha_interstitial | captcha_interstitial | captcha_interstitial/unsolved | yes | 25.0 | 74 | 163 |  |
| cloudflare_interstitial | cloudflare_challenge | cloudflare_challenge/unsolved | yes | 24.9 | 76 | 168 |  |
| normal_form | none | none | yes | 24.9 | 48 | 92 | clean negative control |
| article_mentions_captcha | none | none | yes | 25.2 | 50 | 96 | prose mention must not become a handoff |
| invisible_recaptcha | none | none | yes | 21.9 | 50 | 92 | invisible/v3 scoring is not a visible blocking challenge |
| hidden_recaptcha_container | none | none | yes | 24.4 | 50 | 77 |  |
| empty_recaptcha_container | none | none | yes | 24.7 | 50 | 77 | unrendered placeholder is not yet a blocking widget |
| empty_turnstile_container | none | none | yes | 25.2 | 51 | 78 |  |
| empty_mtcaptcha_container | none | none | yes | 24.8 | 51 | 78 |  |
| small_recaptcha_badge | none | none | yes | 24.9 | 51 | 95 | small badge/invisible affordance must not pause automation |
| heavy_dom_negative | none | none | yes | 30.2 | 49 | 91 | large DOM negative control |
| ordinary_video_iframe | none | none | yes | 25.0 | 50 | 94 |  |

## Handoff timing

| scenario | wall ms | output tokens | success |
| --- | ---: | ---: | --- |
| clearing_fixture | 433.1 | 159 | yes |
| ordinary_wait_fastfail | 132.9 | 261 | yes |
| no_captcha_control | 93.6 | 120 | yes |
