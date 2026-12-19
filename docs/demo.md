# The three-minute video

What to film, in order, with what to say. Everything on screen is the live site:
http://warmcheck-web-021461613547.s3-website.ap-south-1.amazonaws.com/

## 0:00–0:20 — the problem

Screen: the child screen, today's sentence, nothing else moving.

Say: "My mother lives in Shimla. I live in Chennai. Every winter I ask her the same
question — is your room warm tonight? — and every winter she says it's fine. Cold bedrooms
are not fine for someone with COPD: the guidance is 18 °C, and she will never tell me."

## 0:20–0:45 — what it is

Say: "Warmcheck sends one sentence a day, at 6am, to the child. No dashboard. The parent has
one button on her phone. If she hasn't pressed it by 10pm, the sentence gets sharper and her
phone starts talking."

## 0:45–1:20 — the child screen

Point at the sentence, then the two chips, then the line under them.

Say: "Tonight it's 7.6 °C in her room, estimated from a 3.8 °C forecast low in Shimla, a
second-floor room with no heater and poor insulation, against the 18 °C minimum for COPD.
It says estimated because there is no sensor — the screen shows the arithmetic."

## 1:20–1:50 — the 6am run, live

Open "How this sentence was made", press "Run the 6am job now".

Say: "This is the same Lambda EventBridge Scheduler calls at six. It pulls the Open-Meteo
forecast, models the room, and asks Bedrock Nova for one sentence under 30 words. It records
which path wrote it — Bedrock or the deterministic template — with the model, region and
latency, so I can never mistake one for the other."

## 1:50–2:20 — the parent's phone, in her language

Switch to the parent screen. Press **I'm warm**. Show the timestamp.

Open the Tamil parent: `/parent.html?parent=thatha`.

Say: "One button, in her language, because the language comes from her city — Tamil in Ooty,
Bengali in Kolkata, Kannada in Bengaluru. The text is translated by Amazon Translate. The audio
is Polly, and where Polly has no voice for that language the screen says so instead of pretending."

Press the button. Show the timestamp in Tamil.

## 2:20–2:50 — the 10pm escalation, live

Back on the child screen: "Reset today", then "Run the 10pm escalation now". When it lands,
show the urgent sentence. Then the parent screen with the voice card and press Play.

Say: "No press by ten, so Step Functions checks DynamoDB, finds no press, and runs the
escalation: a sharper sentence to me and a voice reminder in her language on her phone."

## 2:50–3:00 — the close

Cut to the CloudWatch dashboard, then the X-Ray trace of the escalation, then back to the child
screen.

Say: "DynamoDB, three Lambdas, API Gateway, Bedrock with a guardrail, Step Functions, Polly,
Translate, Location Service for the city, S3 for the screens, X-Ray and CloudWatch. One
sentence a day, and I stop wondering."

## Before you record

- `POST /api/demo/reset` (or the Reset today button) so the day starts clean.
- Check the run line reads what you want to show. If Bedrock is gated on the account, the
  line says "deterministic fallback" and the honest thing is to leave it on screen and say so.
- Film the parent screen on a phone-shaped window, not a wide desktop window.
