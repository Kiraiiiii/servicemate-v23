## 4c Long-term memory retrieval: keyword+importance+recency vs importance+recency only (top-3)

10 saved facts for Ravi (5 core preferences, 5 recent minor ones), 12 requests that need one fact.

| Request | Needed fact | Keyword rank | Recency-only rank |
|---|---|---|---|
| book me an automatic car | preferred_transmission | 1 | 4 |
| what type of car should I get | preferred_car_type | 1 | 5 |
| cars in my usual city this weekend | usual_city | 1 | 3 |
| deliver the car to my address | address | 1 | 1 |
| what does my plan include | plan | 1 | 2 |
| will there be a seat for my kids | child_seat | 1 | 6 |
| diesel or petrol? | fuel_preference | 1 | 7 |
| what pick up time works | preferred_pickup_time | 1 | 8 |
| can I pay by UPI | payment_preference | 1 | 9 |
| we're going to a wedding again | last_trip_purpose | 1 | 10 |
| I hate driving with a clutch | preferred_transmission | 5 | 4 |
| something big for the whole family | preferred_car_type | 7 | 5 |

- **keyword**: needed fact ranked first 10/12, inside top-3 10/12
- **recency**: needed fact ranked first 1/12, inside top-3 3/12

## 4e Token budget: how the NLU prompt is shared, and what each strategy cuts

Prompt parts for the last turn of the 9-turn chat T100 (estimated tokens, 4 chars/token): instructions 1148, state 19, user 7, memory 33, history 305; total 1512. History is passed in full here (no window) to stress the budget; 1400 and 1250 force cuts.

| Budget | Strategy | Kept tokens | History lines kept | Memories kept | Most relevant memory kept | Last exchange kept |
|---|---|---|---|---|---|---|
| 3000 | priority | 1512 | 18/18 | 5/5 | yes | yes |
| 3000 | oldest_first | 1512 | 18/18 | 5/5 | yes | yes |
| 1400 | priority | 1389 | 10/18 | 5/5 | yes | yes |
| 1400 | oldest_first | 1393 | 12/18 | 0/5 | no | yes |
| 1250 | priority | 1230 | 2/18 | 5/5 | yes | yes |
| 1250 | oldest_first | 1232 | 4/18 | 0/5 | no | yes |

