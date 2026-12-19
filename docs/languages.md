# Languages

The parent's language comes from the city they live in. There is no setting to forget.

| City | Language |
| --- | --- |
| Ooty, Coimbatore, Chennai, Madurai | Tamil |
| Kolkata | Bengali |
| Kochi, Thiruvananthapuram | Malayalam |
| Bengaluru, Mysuru | Kannada |
| Hyderabad | Telugu |
| Pune, Mumbai | Marathi |
| Ahmedabad | Gujarati |
| Amritsar | Punjabi |
| Delhi, Shimla, Lucknow, Jaipur, Chandigarh | Hindi |

Anything not on the list falls back to Hindi.

## How it works

1. The child's sentence is written in English by Bedrock, because the child reads it and the
   clinical numbers are quoted in English.
2. Amazon Translate turns the reminder and the three button labels into the parent's language:
   the parent screen is entirely in that language, including the button.
3. Polly speaks it, where Polly has a voice.

## What Polly actually returned

Tested by synthesis, not by the voice list: the same sentence in nine languages, in ap-south-1,
us-east-1, ap-southeast-1 and eu-west-1. Bytes per character is the tell: a real rendering runs
at roughly 300-550 bytes per character, a stub comes back at about 100 or less and does not
change with the length of the text.

| Language | Polly result | Audio used |
| --- | --- | --- |
| Hindi | real, 539 bytes/char | Hindi |
| Marathi | real, 539 bytes/char (Hindi voice reading Devanagari) | Marathi, labelled |
| Tamil | stub, 99 bytes/char, byte-identical for a 7-character and a 132-character input | Hindi, labelled on screen |
| Malayalam, Kannada, Telugu, Gujarati | stub, ~104-117 bytes/char | Hindi, labelled |
| Bengali, Punjabi | stub, 10 bytes/char | Hindi, labelled |

The same result in every region, so it is not a regional gap: this account has no Tamil,
Bengali, Malayalam, Kannada, Telugu, Gujarati or Punjabi voice. The app detects the stub, falls
back to Hindi audio, and the parent screen says so in words the child can read: "no Tamil voice
on this account, audio is Hindi". The text on the screen is always the real translation.

A paid TTS provider would fix the audio for those seven languages. That is a cost decision,
not a code one.
