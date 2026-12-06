# 🚌 twbus — Taiwan Bus / YouBike

Standing at the bus stop wondering if your bus even exists? Ask me for real-time arrivals, a live view of the whole route, or how many YouBikes are left, and ❤️ your usual stops so next time it's one command and you're off. Bus route data and the YouBike station list refresh automatically every hour.

| Command | Description |
| --- | --- |
| `/bus getroute <route_key>` | Route overview: the arrival status of every stop on the route |
| `/bus getstop <route_key> <stop_id>` | Real-time arrival info for one stop on a route |
| `/bus youbike <station_name>` | Available bikes and free docks at a YouBike station |
| `/bus favorites` | The latest status of all your favorite stops and YouBike stations at once |

Every parameter has autocomplete, so no memorizing IDs: type a route name for `route_key`, `stop_id` lists "[direction] stop name" for the route you picked, and `station_name` searches by station name, address or district. User install is supported too, so once it's on your account you can check buses from other servers.

## Route overview

`/bus getroute` shows the whole route page by page, 20 stops per page. Each line is "status light, stop number, stop name, arrival time", and approaching buses show their plate number (marked "(Full)" when packed).

| Light | Meaning |
| --- | --- |
| 🟢 | Approaching (at or pulling into the stop) |
| 🟡 | Arriving within 3 minutes |
| 🔵 | Regular countdown |
| 🕒 | Only a scheduled time (HH:MM) |
| ⚪ | Other messages, e.g. not departed yet or last bus has left |
| ⚫ | No data |

- ◀️ ▶️ flip pages; past the last page it continues into the other direction and loops forever.
- 🚏 switches between paths (outbound/return and so on); the button shows the current path name.
- 🔄 refreshes the arrival times.
- Pick a stop from the dropdown to jump to its detailed arrival info.

## Stop arrival info

`/bus getstop`, or any stop you open from the route overview, shows:

| Field | Description |
| --- | --- |
| Estimated Arrival / Arrival Status | Minutes and seconds until arrival; "Approaching" when the bus is already at the stop |
| Scheduled Arrival | The HH:MM shown when there's only a timetable time |
| Message | Statuses like "not departed" or "last bus has left" |
| Sequence | Which stop number this is on the route |
| Vehicle Status | Plate numbers of approaching buses, and whether each is "Boardable" or "Full" |
| ⬅️ Prev Stop / Next Stop ➡️ | The neighboring stop names, with the first and last stops marked |
| Coordinates | Click to open Google Maps |

The embed color means something too: green for approaching, orange for within 3 minutes, blue for a regular countdown, yellow for a scheduled time or other message, grey for no data, and red when every approaching bus is full (good luck).

Buttons: 🔄 refresh, ❤️ add/remove favorite, 🗺️ open map, and on the second row ⬅️ previous stop, ➡️ next stop, 🚌 route overview.

## YouBike stations

Shows available bikes, free docks, total docks, station number, operating status, last update time and coordinates. The embed color is based on available bikes versus total docks: green is half or more, yellow is 15%–50%, red is under 15% (basically picked clean). Below it are 🔄 refresh, ❤️ add/remove favorite and 🗺️ map buttons.

## Favorites

- Hit ❤️ on a stop or YouBike result to save it, and hit it again to remove it. Favorites belong to your account and are the same in every server.
- The default limit is **2 stops + 2 YouBike stations**; the bot owner sets the limit.
- `/bus favorites` lists the latest status of everything you saved; pick one from the menu below to open its full arrival or station info as a new message.

## Cooldowns and button rules

- Each person can use a `/bus` command once every **10 seconds**, and YouBike's 🔄 refresh counts toward the same cooldown.
- Buttons on route overviews and stop info can be pressed once every **3 seconds**.
- Only the person who ran the command can use the buttons and menus. Stop and route views go inactive after 5 minutes of no use, YouBike and favorites after 3 minutes; the 🗺️ map link keeps working.

> **Tip:** too lazy for commands? Just ask `/ai` "is the bus at my saved stop coming yet?" — the AI can look up buses, YouBike and your favorites. See "AI Chat".
