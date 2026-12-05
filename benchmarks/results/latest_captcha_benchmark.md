# CAPTCHA benchmark

- accuracy: **100.0%** (28/28)
- false positives: **0**; false negatives: **0**
- median status latency: **25.7 ms**; p95: **27.2 ms**
- median structured-status tokens: **70.0** (positive 80.0, negative 50.0); median full agent-output tokens: **108.0** (positive 122.0, negative 91.5)
- budgets: **pass** (median_status_ms<=80.0, positive_status_tokens<=90, negative_status_tokens<=60, positive_output_tokens<=150, negative_output_tokens<=120, clearing_fixture_ms<=1500.0, auto_handoff_fixture_ms<=1500.0, ordinary_wait_fastfail_ms<=1500.0)

| case | expected | actual | correct | median ms | status tok | output tok | note |
| --- | --- | --- | --- | ---: | ---: | ---: | --- |
| recaptcha_checkbox | recaptcha | recaptcha/unsolved | yes | 26.9 | 80 | 122 |  |
| recaptcha_solved | recaptcha | recaptcha/solved | yes | 25.6 | 62 | 104 |  |
| hcaptcha_checkbox | hcaptcha | hcaptcha/unsolved | yes | 25.6 | 80 | 126 |  |
| hcaptcha_solved | hcaptcha | hcaptcha/solved | yes | 26.5 | 62 | 108 |  |
| turnstile_widget | cloudflare_turnstile | cloudflare_turnstile/unsolved | yes | 25.8 | 84 | 126 |  |
| turnstile_solved | cloudflare_turnstile | cloudflare_turnstile/solved | yes | 25.6 | 66 | 108 |  |
| arkose_widget | funcaptcha | funcaptcha/unsolved | yes | 25.9 | 80 | 126 |  |
| geetest_widget | geetest | geetest/unsolved | yes | 26.6 | 80 | 122 |  |
| friendly_captcha | friendly_captcha | friendly_captcha/unsolved | yes | 26.1 | 81 | 108 |  |
| friendly_captcha_v2_solved | friendly_captcha | friendly_captcha/solved | yes | 25.0 | 66 | 93 |  |
| mtcaptcha | mtcaptcha | mtcaptcha/unsolved | yes | 25.8 | 79 | 123 |  |
| datadome | datadome | datadome/unsolved | yes | 26.4 | 82 | 158 |  |
| datadome_captcha_delivery | datadome | datadome/unsolved | yes | 27.2 | 85 | 129 |  |
| aws_waf | aws_waf | aws_waf/unsolved | yes | 25.7 | 80 | 122 |  |
| generic_iframe | captcha_widget | captcha_widget/unsolved | yes | 25.6 | 79 | 121 |  |
| custom_image_captcha | captcha_widget | captcha_widget/unsolved | yes | 25.5 | 80 | 122 |  |
| captcha_interstitial | captcha_interstitial | captcha_interstitial/unsolved | yes | 25.6 | 74 | 116 |  |
| cloudflare_interstitial | cloudflare_challenge | cloudflare_challenge/unsolved | yes | 25.2 | 76 | 120 |  |
| normal_form | none | none | yes | 26.2 | 48 | 92 | clean negative control |
| article_mentions_captcha | none | none | yes | 25.6 | 50 | 96 | prose mention must not become a handoff |
| invisible_recaptcha | none | none | yes | 27.3 | 50 | 92 | invisible/v3 scoring is not a visible blocking challenge |
| hidden_recaptcha_container | none | none | yes | 26.4 | 50 | 77 |  |
| empty_recaptcha_container | none | none | yes | 24.9 | 50 | 77 | unrendered placeholder is not yet a blocking widget |
| empty_turnstile_container | none | none | yes | 25.4 | 51 | 78 |  |
| empty_mtcaptcha_container | none | none | yes | 27.0 | 51 | 78 |  |
| small_recaptcha_badge | none | none | yes | 23.7 | 51 | 95 | small badge/invisible affordance must not pause automation |
| heavy_dom_negative | none | none | yes | 30.7 | 49 | 91 | large DOM negative control |
| ordinary_video_iframe | none | none | yes | 25.6 | 50 | 94 |  |

## Handoff timing

| scenario | wall ms | output tokens | success |
| --- | ---: | ---: | --- |
| clearing_fixture | 425.8 | 178 | yes |
| auto_handoff_fixture | 425.5 | 178 | yes |
| ordinary_wait_fastfail | 96.3 | 260 | yes |
| no_captcha_control | 93.2 | 120 | yes |
