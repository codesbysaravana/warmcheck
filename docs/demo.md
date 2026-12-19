# The three-minute video

What to film, in order, with what to say. Everything on screen is the live site:
http://warmcheck-web-021461613547.s3-website.ap-south-1.amazonaws.com/

Times below are what the real deployment took on 19 December, measured step by step, so the
edit can be cut to them.

## Before you hit record

1. Reset all three parents: the **Reset today** button on the child screen, once per parent, or
   `POST /api/demo/reset?parent=amma`, `thatha`, `dida`. Three resets took 3.5 s.
2. On the child screen, press **Run the 6am job now** so the sentence is from today and the
   provider line is real. That takes 12.2 s and the status line reports which provider answered.
3. Look at the footer line before you roll: it reads `Gemini …`, `Bedrock …` or
   `deterministic fallback`, and whatever it says is what the video will show. Do not shoot a
   take that says one thing and narrate another.
4. Decide the midnight shot, because there is no button for it yet. See Known waits.

## 0:00 to 0:20, the problem

Screen: the child screen, today's sentence, nothing else moving.

Say: "My mother lives in Shimla. I live in Chennai. Every winter I ask her the same question,
is your room warm tonight, and every winter she says it's fine. Cold bedrooms are not fine for
someone with COPD. The guidance is 18 °C, and she will never tell me."

## 0:20 to 0:45, what it is

Say: "Warmcheck sends one sentence a day, at 6am, to the child. No dashboard. The parent has
one button on her phone. If she has not pressed it by 10pm, the sentence gets sharper and her
phone starts talking. If nothing is wrong that week, it sends nothing at all."

## 0:45 to 1:20, the child screen

Point at the sentence, then the two chips, then the week line under them.

Say: "Tonight the room is estimated at 1.6 °C on Wednesday, the coldest of the next seven
nights, against the 18 °C minimum for COPD. It says estimated because there is no sensor, and
the screen shows the arithmetic: outdoor minimum plus floor plus insulation plus heater. It
picked Wednesday, not tonight, because Wednesday is the night that matters."

## 1:20 to 1:50, the 6am run, live

Open "How this sentence was made", press **Run the 6am job now**. It takes about 12 seconds
and the status line says `Ran. Source: gemini · N ms`.

Say: "This is the same Lambda EventBridge Scheduler calls at six. It pulls the Open-Meteo
forecast for the whole week, models the room for each night, and asks Bedrock for one sentence
under thirty words. It records which path wrote it, with the model and the latency, so I can
never mistake one for the other."

## 1:50 to 2:20, the parent's phone, in her language

Switch to the parent screen for Lakshmi, then to Kannan at `/parent.html?parent=thatha`.

Press **I'm warm** and show the timestamp: 0.8 s.

Say: "One button, in her language, because the language comes from her city. Tamil in Ooty,
Bengali in Kolkata, Kannada in Bengaluru. She can also press 'say it instead' and just speak,
and Amazon Transcribe turns that into the same press. That takes about nine seconds, so cut
it or narrate over it."

## 2:20 to 2:50, the 10pm escalation, live

Back on the child screen: **Reset today**, then **Run the 10pm escalation now**. It lands in
about six seconds.

Say: "No press by ten, so Step Functions checks DynamoDB, finds no press, and runs the
escalation: a sharper sentence to me and a voice reminder in her language on her phone." Then
show the parent screen and press Play.

If the midnight message is in the cut, press **Run the midnight check now** in the same panel.
It takes about eight seconds and puts a second, different card on both screens. Reset in
between if you want the two shots to look like two different nights.

One thing to say out loud if both shots are in the cut: the midnight sentence quotes tonight's
estimate (7.5 °C), while the 6am sentence is about Wednesday (1.6 °C). That is deliberate, the
ladder is always about the night the parent is in, but on screen it looks like two numbers.

## 2:50 to 3:00, the close

Cut to the CloudWatch dashboard, then the X-Ray trace of the escalation, then back to the
child screen. End on Anjali's screen, the quiet one: `Nothing to do tonight`.

Say: "And when nothing is wrong, it says nothing. That is the part I care about most."

## Known waits, measured

| Step | Time | Note |
| --- | --- | --- |
| reset three parents | 3.5 s | one POST each |
| 6am job | 12.2 s | status line covers it |
| child screen open | 1.9 s | S3 plus one API call |
| parent screen open | 2.2 s | same |
| tap press | 0.8 s | instant on screen |
| voice reply | 9.2 s | 7.7 s of that is the Transcribe job |
| 10pm nudge | 6.1 s | Step Functions, DynamoDB check, Translate, Polly |
| midnight second check | 6.1 s | same path, different prompt; 8.1 s when clicked in the UI |
| add a parent | 1.1 s | Location Service geocode plus two writes |

The midnight check has its own demo button now; it polls for about eight seconds before the
second card appears.
