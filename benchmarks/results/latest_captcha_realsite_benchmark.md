# Real-site CAPTCHA benchmark

- solver service: **none**; local vision: **on**
- rendered challenges solved: **12/16** (18 trials)

| kind | solved | median solve ms | methods | median output tokens |
| --- | ---: | ---: | --- | ---: |
| hcaptcha | 0/4 | - | unsolved 4 | 375.5 |
| recaptcha | 2/2 | 144833.2 | local-vision 2 | 380.5 |
| turnstile | 10/10 | 4511.6 | checkbox-click 10 | 344.0 |

| site | trial | detected | method | ms | detail |
| --- | ---: | --- | --- | ---: | --- |
| patrickhlauke | 0 | recaptcha | local-vision | 186434.0 |  |
| patrickhlauke | 1 | recaptcha | local-vision | 103232.4 |  |
| 2captcha-turnstile | 0 | cloudflare_turnstile | checkbox-click | 5702.1 |  |
| 2captcha-turnstile | 1 | cloudflare_turnstile | checkbox-click | 6822.5 |  |
| seleniumbase-turnstile | 0 | cloudflare_turnstile | checkbox-click | 3406.5 |  |
| seleniumbase-turnstile | 1 | cloudflare_turnstile | checkbox-click | 3007.4 |  |
| nopecha-turnstile | 0 | cloudflare_challenge | checkbox-click | 6095.6 |  |
| nopecha-turnstile | 1 | cloudflare_challenge | checkbox-click | 7626.6 |  |
| peet-turnstile | 0 | cloudflare_turnstile | checkbox-click | 3308.8 |  |
| peet-turnstile | 1 | cloudflare_turnstile | checkbox-click | 3196.9 |  |
| 2captcha-cf-challenge | 0 | none | site-blocked | 14732.3 |  |
| 2captcha-cf-challenge | 1 | none | site-blocked | 14562.7 |  |
| nopecha-turnstile-widget | 0 | cloudflare_turnstile | checkbox-click | 4666.3 |  |
| nopecha-turnstile-widget | 1 | cloudflare_turnstile | checkbox-click | 4356.8 |  |
| hcaptcha-demo | 0 | hcaptcha | unsolved | 45301.7 | no configured solver supports hcaptcha |
| hcaptcha-demo | 1 | hcaptcha | unsolved | 45165.1 | no configured solver supports hcaptcha |
| nopecha-hcaptcha | 0 | hcaptcha | unsolved | 45464.9 | no configured solver supports hcaptcha |
| nopecha-hcaptcha | 1 | hcaptcha | unsolved | 45970.9 | no configured solver supports hcaptcha |
