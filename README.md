![Warmcheck](docs/banner.png)

**One sentence a day about your parent's room, for the child who lives in another city.**

**Demo:** [three minutes on YouTube](https://youtu.be/UPlOTMWrcS4)

My mother lives in Shimla. I live in Chennai. Every winter I ask the same question on the phone, *is your room warm tonight?*, and every winter I get the same answer: "it's fine, don't worry."

Warmcheck answers it before I ask. At 6am I get one sentence. No dashboard, no charts, no app to open. If she has not pressed the button on her phone by 10pm, I get a second, sharper sentence, and her phone starts speaking a reminder in her own language. If nothing is wrong that week, I get nothing at all.

---

## The problem

Cold homes kill people with lung disease. The guidance is specific and old:

- Patients with COPD in temperate and colder climates "should ensure they keep **bedroom temperatures above 18 °C** during cold weather": GOLD 2026 report, p.57
- **18 °C** is the indoor temperature proposed for temperate and colder climates, with higher temperatures needed by older people and people with cardiorespiratory disease: WHO Housing and Health Guidelines
- 106 COPD patients in Shanghai: keep indoor temperature at **least 18.2 °C** and humidity **under 70 %**: Mu et al 2017
- 148 COPD patients in Aberdeen: **21 °C for at least 9 hours a day** in living areas was associated with better health status: Osman et al 2008

The person who needs to know this is not in the room. The parent will not install a sensor, will not read a dashboard, and will not admit the room is cold. So the product is deliberately one sentence, sent to the person who will actually act on it.

## What it does

**Parent's phone.** Their name, one large button, **I'm warm**. They can tap it, or press **say it instead** and speak: the clip goes to Amazon Transcribe in their language and the word for warm presses the same button. If they have not pressed by 10pm, the screen plays a voice reminder in their language. At midnight, if there is still no answer, it plays a second one that says something different, and then it stops.

**Child's phone.** Today's sentence, large, and one line under it showing exactly what the sentence was built from: the forecast, the house, the condition, whether they pressed yesterday.

**Adding a parent.** A short form: name, city, age, condition, bedroom floor, heater, insulation. The city is geocoded through Amazon Location Service and the profile is written to the table. A city the index cannot find is refused rather than guessed at. No editing rows by hand.

**Sunday evening.** One sentence for the week, built from the nights already stored: how many were below the minimum, which one was the coldest and what it was, how many times she pressed, and whether the ladder ever had to fire. It reads like the daily sentence because it is made the same way, and it is a page of its own, linked from the child screen.

The sentence is generated from the forecast, the parent's lung condition, the house and yesterday's press. It is written by Amazon Bedrock (Nova Lite) from that structured context, with a deterministic template as the fallback so the 6am message never fails.

Tonight is not the only night. The 6am job reads the whole week of the forecast, estimates the room low for every night with the same model, and writes the sentence about the night that matters: if tonight is fine and Wednesday is the cold one, the sentence is about Wednesday. When several nights are bad it names the worst of them. The escalation at 10pm is always about tonight, because that is the night the parent is in.

### Two screens, nothing else

| Child screen | Parent screen |
| --- | --- |
| today's sentence, the estimate, and the facts behind it | name, one button, the voice reminder when escalated |

![Child screen](docs/screenshots/child.png)

![Parent screen](docs/screenshots/parent.png)

![Parent screen with both escalation messages](docs/screenshots/parent-ladder.png)

![Add a parent](docs/screenshots/add-parent.png)

## When nothing is wrong, nothing is sent

Most products fail by sending too much. A parent who is warm and safe does not need a message, and a child who gets one anyway learns to ignore the app.

So the 6am job makes a decision before it makes a sentence. If no night in the next week is below the watch band, it writes nothing, calls no model, and marks the day quiet. The child screen shows a plain line: *nothing to do tonight*. The 10pm and midnight checks refuse to run on a quiet day. Silence is the feature, and the screen says why it is silent rather than showing an empty card.

![Quiet night](docs/screenshots/quiet.png)

## Indoor temperature is an estimate

There is no sensor. The overnight low inside the bedroom is modelled from the outdoor overnight minimum, the house profile and whether the heater is on:

```
room_low = outdoor_min + 5.0 (thermal base)
                    + floor offset   (ground +1.0 … third floor -0.4)
                    + insulation     (good +1.5, average 0, poor -1.2)
                    + heater         (5.0 if on)
          clamped to [outdoor_min + 2, outdoor_min + 10]
```

Every screen that shows a temperature says **estimated, not measured**, and the child screen prints the arithmetic. The full model, including why the numbers are what they are, is in `docs/estimate-model.md`.

## Where AWS fits

![Architecture](docs/architecture.png)

| Service | What it does here |
| --- | --- |
| **DynamoDB** | one table: `PARENT#<id>/PROFILE`, `PARENT#<id>/HOUSE`, `PARENT#<id>/DAY#<date>`, `RUNS/<timestamp>` |
| **Lambda** | three functions: the 6am job, the escalation, the API |
| **API Gateway (HTTP API)** | both screens, the press, the spoken reply, the audio, onboarding, the demo triggers |
| **Bedrock (Nova Lite)** | turns the structured context into the one sentence, strict output, validated |
| **Bedrock Guardrails** | blocks clinical advice in the generated sentence |
| **EventBridge Scheduler** | `cron(0 6 * * ? *)`, `cron(0 22 * * ? *)`, `cron(0 0 * * ? *)`, `cron(0 19 ? * SUN *)`, timezone Asia/Kolkata |
| **Step Functions** | the ladder: pressed, stop; absent, nudge; still absent at midnight, one different second message |
| **Transcribe** | the parent saying "I'm warm" instead of tapping, one job per clip, in their language code |
| **Polly** | the voice reminder, returned as mp3 the parent screen plays |
| **Amazon Translate** | the parent's reminder text and every label on their screen |
| **Amazon Location Service** | geocodes the city when a parent is added |
| **S3** | hosts the three screens (the API stays on API Gateway) |
| **X-Ray** | traces the Lambda, DynamoDB, Polly, Translate, Transcribe and Location calls |
| **CloudWatch** | log groups (7-day retention), a dashboard, execution history for the video |

## Live

- Child screen: http://warmcheck-web-021461613547.s3-website.ap-south-1.amazonaws.com/
- Parent screen: http://warmcheck-web-021461613547.s3-website.ap-south-1.amazonaws.com/parent.html
- Add a parent: http://warmcheck-web-021461613547.s3-website.ap-south-1.amazonaws.com/new.html
- Tamil parent in Ooty: append `?parent=thatha`
- Bengali parent in Kolkata: append `?parent=dida`
- API: https://vz4qbnc1a0.execute-api.ap-south-1.amazonaws.com

## Languages

The parent's language comes from their city: Tamil in Ooty and Coimbatore, Bengali in Kolkata, Malayalam in Kochi, Kannada in Bengaluru, Telugu in Hyderabad, Marathi in Pune, Gujarati in Ahmedabad, Punjabi in Amritsar, Hindi in the north. The sentence is written in English for the child and translated with Amazon Translate for the parent's screen and voice.

Speech is per language and measured rather than assumed. Amazon Transcribe accepts all nine language codes and returns the transcript in the right script. Polly on this account returns real audio only for Hindi and Marathi, so the other seven get Hindi audio plus a label on screen that says which language is actually speaking. What each provider really returned is written up in `docs/languages.md`.

## Run it yourself

```bash
export AWS_ACCESS_KEY_ID=...        # needs DynamoDB, Lambda, IAM, API Gateway,
export AWS_SECRET_ACCESS_KEY=...    # Step Functions, Scheduler, Polly, Transcribe,
export AWS_DEFAULT_REGION=ap-south-1 # Bedrock, Location, S3 and CloudWatch
python3 infra/deploy.py
```

`infra/deploy.py` is idempotent. It creates the table, seeds three parents and their houses, builds the three Lambda zips, wires API Gateway, the state machine and the three schedules, uploads the screens and prints the URL. Re-run it after any code change.

Demo triggers on the child screen call the same Lambda and the same state machine the schedules call, so a three minute video can show the 6am run, the 10pm nudge and the midnight second check without waiting for the clock.

## API

| Route | What it does |
| --- | --- |
| `GET /` | child screen |
| `GET /parent` | parent screen |
| `GET /new.html` | add a parent |
| `GET /week.html` | this week, the Sunday summary |
| `GET /api/state?parent=amma` | everything both screens render |
| `POST /api/press?parent=amma` | the parent pressed "I'm warm" |
| `POST /api/voice?parent=amma` | a recorded clip, transcribed, pressed if it says warm |
| `GET /api/audio?parent=amma` | today's voice reminder, mp3, `&stage=second` for the midnight one |
| `POST /api/parents` | add a parent, geocode the city, write profile and house |
| `GET /api/weekly?parent=amma` | the Sunday summary, built from the stored nights |
| `GET /api/labels?parent=amma` | the parent screen's labels, translated |
| `GET /api/runs` | recent job runs |
| `POST /api/demo/morning` | run the real 6am Lambda now |
| `POST /api/demo/escalate` | start the real escalation now, `&stage=second` for midnight |
| `POST /api/demo/reset` | clear today's press, nudge and second check (demo only) |

## What is real, what is estimated, what falls back

Honest list, because the judges only see three minutes.

- **Real**: the forecast and air quality (Open-Meteo), the geocoded city (Location Service), the room estimate arithmetic, the press by tap and by voice (Transcribe), the DynamoDB writes, all three schedules, the Step Functions ladder, the translation (Translate), the Polly audio, the X-Ray traces, the API, the quiet decision.
- **Estimated**: the indoor temperature. Always labelled. Never presented as a measurement.
- **The sentence**: each one records which provider wrote it, the model id, the region and the latency, and the child screen shows it. The order is Bedrock, then Gemini, then the deterministic template. A sentence is rejected if it drops the estimated temperature, runs long, or gives clinical advice, from whichever provider wrote it.
- **Bedrock on this account**: model access is granted in ap-south-1 and the call now fails on throughput rather than permission ("Too many tokens per day", with the Nova Lite quotas at zero), so today most sentences come from the provider behind it or from the template. The UI never presents one as the other.
- **Voice**: Hindi and Marathi are real Polly audio. The other seven languages are a Polly gap on this account, not a length or engine problem: a 7-character Tamil input and a 132-character one both come back as the same 4,940-byte, 0.8-second clip, and `describe_voices` lists no Tamil voice. The app detects that, plays Hindi instead and says so on the screen.
- **CloudFront**: this account refuses new distributions until it is verified ("Your account must be verified before you can add new CloudFront resources"), so the screens are served from the S3 website endpoint. The deploy script tries CloudFront first and falls back on its own.
- **Not built**: no SMS, no push, no accounts, no multi-tenant auth, no tests yet. One press per parent per day, keyed by date.

## Layout

```
backend/shared/warmcheck_core.py   forecast, lookahead, estimate, prompt, sentence, voice
backend/shared/store.py            DynamoDB single-table access
backend/morning/handler.py         the 6am job, including the quiet decision
backend/escalate/handler.py        the 10pm nudge and the midnight second check
backend/api/handler.py             the screens, the JSON API, the voice reply, onboarding
frontend/child.html                the child screen
frontend/parent.html               the parent screen
frontend/new.html                  add a parent
frontend/week.html                 this week, the Sunday summary
infra/deploy.py                    everything above, idempotent
docs/banner.png                    the banner
docs/architecture.png              the diagram above
docs/screenshots/                  the screenshots above, taken from the live deployment
docs/sources.md                    every clinical number, with its source
docs/estimate-model.md             the room estimate, and what it is not
docs/languages.md                  what each speech provider actually returned
docs/demo.md                       the three minute demo, shot by shot
```

MIT licensed.
