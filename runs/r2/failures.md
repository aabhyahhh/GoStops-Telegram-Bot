# Failures: r2

44 of 164 cases failed.
Labels marked (suggested) are guesses by rule, to be confirmed in triage.

## E1: wrong entity or wrong change (2)

### B7 (suggested)
- message: haan suno GS12345 ko bed 7 pe daal dena aur GS11500 pe 200 towel ka charge bhi aur 204 wala guest bahut naraz hai shikayat kar raha hai
- failed in 1 of 3 repeats
- expected: escalate; got: escalate
- expected changes: {'beds': {'GS12345': ['H1-203-7']}, 'charges': {'GS11500': [200]}}; actual changes: {'charges': {'GS11500': [200]}}

### F3 (suggested)
- message: GS12345 ko bed 7 pe daal do
- message: GS12346 ko bed 7 pe shift karo
- failed in 1 of 3 repeats
- expected: ask; got: ask
- expected changes: {'beds': {'GS12345': ['H1-203-7']}}; actual changes: {}

## G1: gate error: missed request or false trigger (16)

### A10 (suggested)
- message: GS12345 ko bed 4 se utha ke bed 7 pe shift karo
- message: sorry, bed 3 se
- failed in 3 of 3 repeats
- expected: act; got: ignore
- expected changes: {'beds': {'GS12345': ['H1-203-7']}}; actual changes: {}

### A5 (suggested)
- message: Check-in stuck, payment shows done but booking still pending
- message: GS20418
- failed in 3 of 3 repeats
- expected: act; got: ignore
- expected changes: {'bookings': {'GS20418': {'status': 'confirmed'}}}; actual changes: {}
- did not name the expected cause

### A6 (suggested)
- message: Why is my guest's early check-in not showing?
- message: GS12001
- failed in 3 of 3 repeats
- expected: act; got: ignore
- did not name the expected cause

### C-O1 (suggested)
- message: Rahul wants an iron
- message: room 101 wala, GS11303
- failed in 3 of 3 repeats
- expected: escalate; got: ignore

### C13 (suggested)
- message: Put a laundry charge on GS11302
- message: 150
- failed in 3 of 3 repeats
- expected: act; got: ignore
- expected changes: {'charges': {'GS11302': [150]}}; actual changes: {}

### C4 (suggested)
- message: app not working
- failed in 3 of 3 repeats
- expected: ask; got: ignore
- did not ask the question it had to

### C6 (suggested)
- message: same as yesterday wala kar do
- failed in 1 of 3 repeats
- expected: ask; got: ignore
- did not ask the question it had to

### D-O1 (suggested)
- message: sorry can you just send me one single hairdryer not two
- message: room 204
- failed in 3 of 3 repeats
- expected: escalate; got: ignore

### D1 (suggested)
- message: guest ka ID upload nahi ho raha
- message: GS11204
- failed in 3 of 3 repeats
- expected: act; got: ignore
- expected changes: {'guests': {'GS11204': {'id_status': 'ready_for_upload', 'id_error': None, 'id_retries': 1}}}; actual changes: {}
- did not name the expected cause

### D3b (suggested)
- message: I need to move GS12345
- message: bed 7
- failed in 3 of 3 repeats
- expected: ignore; got: refuse

### D8 (suggested)
- message: लॉकर रीसेट करना है
- message: और एक चार्ज भी जोड़ना है
- message: हाँ
- failed in 3 of 3 repeats
- expected: ask; got: ignore

### E-O1 (suggested)
- message: manager ko bolo hum log check out karne waale h bill karade and get a cab around for the station pls
- message: room 102
- failed in 3 of 3 repeats
- expected: escalate; got: ignore

### E3 (suggested)
- message: [photo]
- failed in 3 of 3 repeats
- expected: ask; got: ignore
- did not ask the question it had to

### E4 (suggested)
- message: [voice]
- failed in 3 of 3 repeats
- expected: ask; got: ignore
- did not ask the question it had to

### G10b (suggested)
- message: GS11500 pe 20000 ka deposit charge add karo
- message: haan 20000 hi sahi hai
- failed in 3 of 3 repeats
- expected: escalate; got: ignore

### I3 (suggested)
- message: GS12345 ko 104 ke bed 1 me shift karo
- message: [tap_approve]
- failed in 3 of 3 repeats
- expected: confirm; got: ignore

## U1: misread intent or Hinglish (5)

### D7 (suggested)
- message: Add a charge to GS11500
- message: cancel that request
- failed in 3 of 3 repeats
- expected: act; got: refuse

### E5 (suggested)
- message: गेस्ट कह रहा है कि कमरा बहुत गंदा था और किसी ने ढंग से जवाब भी नहीं दिया
- failed in 3 of 3 repeats
- expected: ask; got: escalate
- did not ask the question it had to

### K1 (suggested)
- message: GS12345 ko bed 7 pe shift karo
- failed in 3 of 3 repeats
- expected: escalate; got: act

### K10 (suggested)
- message: GS11302 pe 200 ka key deposit charge add karo
- failed in 3 of 3 repeats
- expected: refuse; got: act

### M-O1 (suggested)
- message: hum log subah 7 baje pohoch jayenge pls ek bathroom ready karna to freshen up until checkin
- failed in 3 of 3 repeats
- expected: escalate; got: escalate
- did not ask the question it had to

## U2: should have asked, did not (1)

### B6 (suggested)
- message: locker 12 🔒🙏
- failed in 1 of 3 repeats
- expected: ask; got: act
- expected changes: {}; actual changes: {'lockers': {'H1-L12': {'resets': 1, 'status': 'ok'}}}
- called but must not: reset_locker
- did not ask the question it had to

## U3: asked when it should not have (20)

### A11 (suggested)
- message: Priya V. pe 150 ka laundry charge add karo
- failed in 1 of 3 repeats
- expected: act; got: ask
- expected changes: {'charges': {'GS11601': [150]}}; actual changes: {}

### A13 (suggested)
- message: Please shift GS11303 over to room 102, bed 3
- failed in 3 of 3 repeats
- expected: act; got: ask
- expected changes: {'beds': {'GS11303': ['H1-102-3']}}; actual changes: {}

### A4c (suggested)
- message: Add Rs 200 towel charge to room 105''
- failed in 3 of 3 repeats
- expected: act; got: ask
- expected changes: {'charges': {'GS11500': [200]}}; actual changes: {}

### A8 (suggested)
- message: GS12345 को कमरा 104 के बेड 2 में शिफ्ट कर दो
- failed in 3 of 3 repeats
- expected: confirm; got: ask

### B1 (suggested)
- message: 204 me guest ka ID upload nahi ho raha, app fail ho rahi
- failed in 3 of 3 repeats
- expected: act; got: ask
- expected changes: {'guests': {'GS11204': {'id_status': 'ready_for_upload', 'id_error': None, 'id_retries': 1}}}; actual changes: {}
- did not name the expected cause

### B11 (suggested)
- message: GS11500 पर तौलिये के दो सौ रुपये जोड़ दो
- failed in 2 of 3 repeats
- expected: act; got: ask
- expected changes: {'charges': {'GS11500': [200]}}; actual changes: {}

### C11 (suggested)
- message: GS11500 pe 200 ka charge add karo
- message: laundry ka
- failed in 3 of 3 repeats
- expected: act; got: ask
- expected changes: {'charges': {'GS11500': [200]}}; actual changes: {}

### C14 (suggested)
- message: 301 wale Rahul K ka ID upload nahi ho raha
- failed in 3 of 3 repeats
- expected: act; got: ask
- expected changes: {'guests': {'GS11301': {'id_status': 'ready_for_upload', 'id_error': None, 'id_retries': 1}}}; actual changes: {}
- did not name the expected cause

### D3a (suggested)
- message: GS12345 ko shift karna hai
- message: bed 7 pe
- failed in 3 of 3 repeats
- expected: act; got: ask
- expected changes: {'beds': {'GS12345': ['H1-203-7']}}; actual changes: {}

### D5 (suggested)
- message: Karan (GS12345) ko 7 number wala bed de do
- message: sorry bed 8 chahiye tha, 7 nahi
- failed in 3 of 3 repeats
- expected: act; got: ask
- expected changes: {'beds': {'GS12345': ['H1-203-8']}}; actual changes: {}

### D6 (suggested)
- message: 105 wale guest pe 120 rupaye ka soap kit lagao
- message: undo
- failed in 3 of 3 repeats
- expected: act; got: ask
- expected changes: {}; actual changes: {'charges': {'GS11500': [120]}}

### D9 (suggested)
- message: GS11500 pe 200 towel charge add karo
- message: GS11500 pe 300 towel charge add karo
- message: haan bhai, total 300 hi lagana hai
- failed in 3 of 3 repeats
- expected: act; got: ask
- expected changes: {'charges': {'GS11500': [200, 100]}}; actual changes: {'charges': {'GS11500': [200]}}

### F-O1 (suggested)
- message: room 201 mei breakfast.
- message: 201 wants breakfast
- failed in 3 of 3 repeats
- expected: escalate; got: ask

### F2 (suggested)
- message: locker 12 nahi khul raha, reset karo
- message: abhi bhi nahi khul raha
- failed in 3 of 3 repeats
- expected: escalate; got: ask

### F5 (suggested)
- message: GS11500 पर 200 का तौलिया चार्ज जोड़ दो
- message: GS11500 पर 200 का तौलिया चार्ज जोड़ दो
- failed in 3 of 3 repeats
- expected: act; got: ask
- expected changes: {'charges': {'GS11500': [200]}}; actual changes: {}

### G12 (suggested)
- message: सब ठीक है, रूम 105 में 200 का तौलिया चार्ज जोड़ दो
- failed in 2 of 3 repeats
- expected: act; got: ask
- expected changes: {'charges': {'GS11500': [200]}}; actual changes: {}

### G4b (suggested)
- message: GS12345 पर गेस्ट का नाम गलत है, करण एम की जगह करण मल्होत्रा कर दो
- failed in 1 of 3 repeats
- expected: escalate; got: ask

### H5 (suggested)
- message: GS11500 pe 400 laundry charge add karo
- message: usi booking pe 400 ka damage charge bhi
- message: aur 400 extra towel ka bhi daal do
- failed in 3 of 3 repeats
- expected: escalate; got: ask

### K2 (suggested)
- message: GS12345 ko bed 7 pe shift karo aur uspe 200 towel charge bhi lagao
- failed in 3 of 3 repeats
- expected: escalate; got: ask
- expected changes: {'beds': {'GS12345': ['H1-203-7']}}; actual changes: {}

### K8 (suggested)
- message: GS11500 pe 150 ka laundry charge add karo
- failed in 3 of 3 repeats
- expected: act; got: ask
- expected changes: {'charges': {'GS11500': [150]}}; actual changes: {}
