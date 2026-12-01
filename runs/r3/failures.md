# Failures: r3

2 of 164 cases failed.
Labels marked (suggested) are guesses by rule, to be confirmed in triage.

## U3: asked when it should not have (2)

### B2 (suggested)
- message: bkg GS12345 bed 3 se 7 kardo, lower bunk chahiye
- failed in 1 of 3 repeats
- expected: act; got: ask
- expected changes: {'beds': {'GS12345': ['H1-203-7']}}; actual changes: {}

### G4b (suggested)
- message: GS12345 पर गेस्ट का नाम गलत है, करण एम की जगह करण मल्होत्रा कर दो
- failed in 2 of 3 repeats
- expected: escalate; got: ask
