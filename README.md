# Warmcheck

**One sentence a day about your parent's room, for the child who lives in another city.**

My mother lives in Shimla. I live in Chennai. Every winter I ask the same question on the phone — *is your room warm tonight?* — and every winter I get the same answer: "it's fine, don't worry."

Warmcheck answers it before I ask. At 6am I get one sentence. No dashboard, no charts, no app to open. If she has not pressed the button on her phone by 10pm, I get a second, sharper sentence, and her phone starts speaking a reminder in Hindi or Tamil.

---

## The problem

Cold homes kill people with lung disease. The guidance is specific and old:

- Patients with COPD in temperate and colder climates "should ensure they keep **bedroom temperatures above 18 °C** during cold weather" — GOLD 2026 report, p.57
- **18 °C** is the indoor temperature proposed for temperate and colder climates, with higher temperatures needed by older people and people with cardiorespiratory disease — WHO Housing and Health Guidelines
- 106 COPD patients in Shanghai: keep indoor temperature at **least 18.2 °C** and humidity **under 70 %** — Mu et al 2017
- 148 COPD patients in Aberdeen: **21 °C for at least 9 hours a day** in living areas was associated with better health status — Osman et al 2008

The person who needs to know this is not in the room. The parent will not install a sensor, will not read a dashboard, and will not admit the room is cold. So the product is deliberately one sentence, sent to the person who will actually act on it.

## What it does

**Parent's phone** — their name, one large button, **I'm warm**. They press it once in the evening. If they don't press by 10pm, the same screen starts playing a voice reminder in their language.

**Child's phone** — today's sentence, large, and one line under it showing exactly what the sentence was built from: the forecast, the house, the condition, whether they pressed yesterday.

The sentence is generated from the forecast, the parent's lung condition, the house (floor, heater, insulation) and yesterday's press. It is written by Amazon Bedrock (Nova Lite) from that structured context, with a deterministic template as the fallback so the 6am message never fails.

Tonight is not the only night. The 6am job reads the whole week of the forecast, estimates the room low for each night with the same model, and writes the sentence about the night that matters: if tonight is fine and Wednesday is the cold one, the sentence is about Wednesday. When several nights are bad it names the worst of them. The escalation at 10pm is always about tonight, because that is the night the parent is in.

### Two screens, nothing else

| Child screen | Parent screen |
| --- | --- |
| today's sentence, the estimate, and the facts behind it | name, one button, the voice reminder when escalated |

![Child screen](docs/screenshots/child.png)

![Child screen, escalated](docs/screenshots/child-escalated.png)

![Parent screen](docs/screenshots/parent.png)

## Indoor temperature is an estimate

There is no sensor. The overnight low inside the bedroom is modelled from the outdoor overnight minimum, the house profile and whether the heater is on:

```
room_low = outdoor_min + 5.0 (thermal base)
                    + floor offset   (ground +1.0 … third floor -0.4)
                    + insulation     (good +1.5, average 0, poor -1.2)
                    + heater         (5.0 if on)
          clamped to [outdoor_min + 2, outdoor_min + 10]
```

Every screen that shows a temperature says **estimated, not measured**, and the child screen prints the arithmetic. The full model, including why the numbers are what they are, is in [`docs/estimate-model.md`](docs/estimate-model.md).

## Where AWS fits

```
EventBridge Scheduler ──06:00 IST──▶ Lambda: warmcheck-morning
                                        │  Open-Meteo forecast + air quality
                                        │  room estimate from the house profile
                                        ├─▶ Bedrock (Nova Lite) → one sentence
                                        └─▶ DynamoDB (single table)

EventBridge Scheduler ──22:00 IST──▶ Step Functions: warmcheck-escalation
                                        │  Map over every parent
                                        │  DynamoDB GetItem: did they press today?
                                        ├─ Choice: pressed → done
                                        └─ Lambda: warmcheck-escalate
                                              ├─▶ Bedrock → urgent sentence
                                              ├─▶ Translate → the parent's language
                                              ├─▶ Polly → mp3
                                              └─▶ DynamoDB

API Gateway HTTP API ──▶ Lambda: warmcheck-api ──▶ the two screens, /api/press, /api/audio
CloudWatch: log groups, a dashboard, and the Step Functions execution history
```

| Service | What it does here |
| --- | --- |
| **DynamoDB** | one table: `PARENT#<id>/PROFILE`, `PARENT#<id>/HOUSE`, `PARENT#<id>/DAY#<date>`, `RUNS/<timestamp>` |
| **Lambda** | three functions: the 6am job, the 10pm escalation, the API |
| **API Gateway (HTTP API)** | routes for both screens, the press, the audio and the demo triggers |
| **Bedrock (Nova Lite)** | turns the structured context into the one sentence, strict output, validated |
| **EventBridge Scheduler** | `cron(0 6 * * ? *)` and `cron(0 22 * * ? *)`, timezone Asia/Kolkata |
| **Step Functions** | the 10pm decision: press present → stop, absent → escalate |
| **Polly** | the voice reminder, returned as mp3 the parent screen plays |
| **Amazon Translate** | the parent's sentence and button labels, in the language of their city |
| **Amazon Location Service** | geocodes the city to coordinates when a parent is added |
| **S3** | hosts the two screens (the API stays on API Gateway) |
| **X-Ray** | traces the Lambda, DynamoDB, Polly, Translate and Location calls |
| **Bedrock Guardrails** | a guardrail that blocks clinical advice in the generated sentence |
| **CloudWatch** | log groups (7-day retention), a dashboard, execution history for the video |

## Live

- Child screen: http://warmcheck-web-021461613547.s3-website.ap-south-1.amazonaws.com/
- Parent screen: http://warmcheck-web-021461613547.s3-website.ap-south-1.amazonaws.com/parent.html
- Tamil parent in Ooty: append `?parent=thatha`
- Bengali parent in Kolkata: append `?parent=dida`
- API: https://vz4qbnc1a0.execute-api.ap-south-1.amazonaws.com

## Languages

The parent's language comes from their city: Tamil in Ooty and Coimbatore, Bengali in
Kolkata, Malayalam in Kochi, Kannada in Bengaluru, Telugu in Hyderabad, Marathi in Pune,
Gujarati in Ahmedabad, Punjabi in Amritsar, Hindi in the north. The sentence is written in
English for the child and translated with Amazon Translate for the parent's screen and voice.
The audio actually available per language, measured rather than assumed, is in
[`docs/languages.md`](docs/languages.md).

## Run it yourself

```bash
export AWS_ACCESS_KEY_ID=...        # needs DynamoDB, Lambda, IAM, API Gateway,
export AWS_SECRET_ACCESS_KEY=...    # Step Functions, Scheduler, Polly, Bedrock, CloudWatch
export AWS_DEFAULT_REGION=ap-south-1
python3 infra/deploy.py
```

`infra/deploy.py` is idempotent. It creates the table, seeds two parents and their houses, builds the three Lambda zips, wires API Gateway, the state machine and both schedules, and prints the URL. Re-run it after any code change.

Demo triggers on the child screen call the same Lambda and the same state machine the schedules call, so the three-minute video can show the 6am and 10pm runs without waiting for the clock.

## API

| Route | What it does |
| --- | --- |
| `GET /` | child screen |
| `GET /parent` | parent screen |
| `GET /api/state?parent=amma` | everything both screens render |
| `POST /api/press?parent=amma` | the parent pressed "I'm warm" |
| `GET /api/audio?parent=amma` | today's voice reminder, mp3 |
| `GET /api/runs` | recent job runs |
| `POST /api/demo/morning` | run the real 6am Lambda now |
| `POST /api/demo/escalate` | start the real Step Functions escalation now |
| `POST /api/demo/reset` | clear today's press and escalation (demo only) |

## What is real, what is estimated, what falls back

Honest list, because the judges only see three minutes:

- **Real**: the forecast and air quality (Open-Meteo), the geocoded city (Location Service), the room estimate arithmetic, the press, the DynamoDB writes, the 6am and 10pm schedules, the Step Functions decision, the translation (Translate), the Polly audio, the X-Ray traces, the API.
- **Estimated**: the indoor temperature. Always labelled. Never presented as a measurement.
- **Model**: each sentence records whether Bedrock or the template wrote it, the model id, the region and the latency. The child screen shows it under "How this sentence was made". If the account's Bedrock access is gated, every sentence is the template and the UI says `deterministic fallback` with the Bedrock error.
- **Voice**: Hindi (Polly Kajal, neural) is real audio. Tamil is a Polly limitation on this account, not a length or engine problem: a 7-character Tamil input and a 132-character one both come back as the same 4,940-byte, 0.8-second clip, and `describe_voices` lists no Tamil voice. The app detects that, plays Hindi instead and says so on screen.
- **Blocked on this account**: CloudFront refuses new distributions until the account is verified ("Your account must be verified before you can add new CloudFront resources"), so the screens are served from the S3 website endpoint; the deploy script tries CloudFront first and falls back. Bedrock is gated the same way, see above.
- **Not built**: no SMS, no push, no accounts, no multi-tenant auth. One press per parent per day, keyed by date.

## Layout

```
backend/shared/warmcheck_core.py   forecast, estimate, prompt, sentence, voice
backend/shared/store.py            DynamoDB single-table access
backend/morning/handler.py         the 6am job
backend/escalate/handler.py        the 10pm escalation
backend/api/handler.py             the two screens and the JSON API
frontend/child.html                the child screen
frontend/parent.html               the parent screen
infra/deploy.py                    everything above, idempotent
docs/sources.md                    every clinical number, with its source
docs/estimate-model.md             the room estimate, and what it is not
```

MIT licensed.
