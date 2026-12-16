# How eve-tools recommends market prices

The tool looks for the highest net proceeds at a price that fits your clearance target and protects the value of your stock. It uses current offers, recent trading activity, and the proceeds you could earn through other sale routes. The clearance estimate assumes the order book and demand hold steady.

## What goes into a recommendation

| Input | What the tool does with it |
|---|---|
| Your inventory | Combines stacks of the same type and prices the new quantity. |
| Your character and corporation orders | Adds verified outstanding units of the same item at the same station to the stock that needs to clear. It removes those known orders from the competing public book. |
| Current station orders | Uses sell offers to estimate competition and buy offers to value an immediate sale. |
| Regional daily history | Estimates how much demand might reach your orders and how unusual the current prices are. |
| Your rates and alternatives | Accounts for sales tax, broker fees, freight, corporation buyback and any cost or minimum price you supply. |
| Your target and protections | Uses your turnover target and enabled price limits to decide which candidates can be recommended. |

An **ask** is an offer to sell at a price. A **bid** is an offer to buy at a price. The **order book** contains the outstanding offers. **Depth** is the quantity available at a price or across several prices. For example, a 100 ISK bid for 10 units tells you what you can earn on those 10 units. You need more bids to value an immediate sale of 5,000 units.

The public book gives prices and quantities without identifying the owner. If the tool cannot verify ownership, it uses the public book and warns about possible competition with your own orders. Verified outstanding stock counts toward clearance and importer exposure. Listing proceeds and the import cover only the new inventory.

## 1. Find a useful local price

A small, cheap listing can sell before your larger batch. Pricing every unit against it can reduce proceeds. The tool estimates a representative price by starting at the cheapest external ask and adding offers until their combined volume reaches the **depth probe**. The probe is 5% of credible external listed volume, rounded up. It is limited to the number of new units and the number expected to sell within the balanced target.

Asks above the historical cap contribute no volume to the probe. For example, a million units at 5,000 ISK cannot overwhelm a book trading around 100 ISK. The model still counts an ask in the clearance queue whenever its price puts it ahead of your candidate. If the credible book is empty, the report flags the missing anchor. Other enabled ceilings can still protect a candidate. [Research on order-book depth and price impact](https://arxiv.org/abs/1011.6402).

Suppose you bring 5,000 units, and balanced demand can clear at least that many by your target. The credible external book shows 100 units at 950 ISK, 4,900 at 1,000 ISK, and 95,000 at 1,050 ISK. The probe is 5,000 units. The **depth anchor** is 1,000 ISK, and the **local cap** is 999.90 ISK, one valid price increment below it.

## 2. Compare the asking price with history

The tool uses complete UTC days. The default windows are seven recent days and 30 longer-term days. A change to your clearance target leaves both windows intact. A new listing needs at least three trading days in the recent window and seven in the longer window.

The **median** is the middle value after sorting the daily average prices. It gives the model a typical recent level with less sensitivity to a single unusual day. The **median absolute deviation**, or **MAD**, measures how far a typical observation lies from its median. To find it, take the distance of each value from the median, then take the median of those distances.

For daily prices of 90, 95, 100, 105, and 200 ISK, the median is 100. The distances are 10, 5, 0, 5 and 100. Their median is 5 ISK, so the MAD is 5. The 200 ISK day is visible without making a 100 ISK swing look typical. See [NIST's guide to measures of spread](https://itl.nist.gov/div898/handbook/eda/section3/eda356.htm) for MAD, standard deviation, and the interquartile range. The interquartile range is the spread of the middle half of the sample.

The recent median sets the centre of the **historical band**. Multiply the longer-window MAD by 1.4826 to put it on a scale comparable to standard deviation for bell-shaped data. The distance from the centre to the top of the band is twice that scaled MAD, or 2% of the recent median if greater. The **historical cap** is the higher of the top of the band and 110% of the recent median. A volatile history can raise the cap. The 110% comparison provides room above the median even for flat prices. The observed band gives no probability of a future price. For the origin of the scale factor, see the [R documentation on scaled MAD](https://stat.ethz.ch/R-manual/R-devel/library/stats/html/mad.html).

For the running example, a recent median of 980 ISK and a MAD of 30 put the top of the band at 1,068.96 ISK. The 110% rule sets the historical cap at 1,078 ISK.

The **modified z-score** expresses how unusual a day's average price is relative to the longer window. Subtract the longer-window median, multiply the difference by 0.6745, and divide by MAD. The tool flags a score below −3.5 or above 3.5. If MAD is zero, the score is undefined and the tool skips that test. It also flags sparse trading, a median shift over 10%, scaled MAD over 10% of the longer-window median, or recent daily volume below half the longer-window rate. The tool keeps flagged observations because they can reflect real market changes. See [NIST's guide to detecting outliers](https://itl.nist.gov/div898/handbook/eda/section3/eda35h.htm).

The history report can show a regional volume-weighted average calculated from the published daily averages and volumes. This is an aggregate reference. The depth-weighted quotes used for Jita and local bids come from current orders. Search for regional market history in the [ESI API Explorer](https://developers.eveonline.com/api-explorer#/operations/GetMarketsRegionIdHistory) to see the source fields.

## 3. Estimate clearance time

ESI reports total daily volume for the region. The tool divides by the full number of calendar days, including days with no reported trades. It estimates **effective daily demand** by multiplying this rate by a share. The share accounts for the fact that only some regional trades could fill your listing.

| Scenario | Share of regional volume |
|---|---:|
| Conservative | 10% |
| Balanced | 25% by default |
| Optimistic | 50% |

Set the balanced share globally, by hub, or by item. The report shows the share and its source alongside regional daily volume, trading days, the published order count when available, and visible supply at the station and in the region. The JSON report also shows the share needed to clear by your target at the chosen price. Supply shows where offers are listed. History gives regional turnover and activity. Neither feed identifies how much demand comes from buyers accepting asks at your station, so these estimates have no assigned probability.

**Estimated clearance days = (units in the listing + units ahead in the queue) ÷ effective daily demand**

For a new listing, all cheaper or equal-priced asks count ahead, including your own verified older listings at those prices. Each existing order keeps its own price, remaining quantity, and age. Cheaper asks and older or equal-priority asks at its price count ahead. For the entire position, the tool uses the longest estimate across the new listing and the existing orders. A proposed new listing also goes ahead of any existing order priced higher. The position estimate assumes each order can stay active long enough to sell. The report flags expiry risk and leaves the combined estimate blank when ownership is unverified.

If the region trades 280,000 units in seven days, balanced demand is 10,000 a day. Suppose you list 5,000 units at 995 ISK. With 100 cheaper units ahead, your new listing takes about **0.51 days**. If you also have 1,000 units at 1,000 ISK, those units have the cheaper 100 and your new 5,000 ahead of them. With no older offers at 1,000 ISK in this queue example, the whole position takes **0.61 days**.

## 4. Set the import ceiling and the minimum price

### Competing imports

A trader may buy at Jita, haul the goods, and sell them where prices are higher. The **import cap** estimates the local sale price at which that trader would earn the allowed return. You can configure a different reference hub.

The tool adds reference-hub sell offers from cheapest upward to estimate acquisition cost. **Volume-weighted average price**, or **VWAP**, divides the total cost by the units bought. Buying 100 units at 700 ISK and 900 at 800 ISK costs an average of 790 ISK per unit. The model considers the full position, smaller fractions, the available depth, and a lot that fits a DST load. [Nasdaq's index calculation manual explains volume weighting](https://indexes.nasdaq.com/docs/calculation_manual_equities_and_commodities.pdf#page=6).

The **landed cost** adds configured acquisition fees and freight to the purchase price. At 52 million ISK per 62,500 m³, a full DST costs **832 ISK per packaged m³**. A 0.19 m³ unit gets **158.08 ISK** of freight. The model assumes other goods fill the remaining cargo space.

The break-even price covers landed cost after the importer's sales tax and broker fee. The capped price covers that cost plus a return. For example, buying at 758.29 ISK and paying 158.08 ISK freight gives a landed cost of 916.37 ISK per unit. With 10.5% combined fees and a lot large enough for the percentage fee to exceed the minimum, break-even is 1,023.88 ISK. A 3.5% return raises the cap to about 1,059.71 ISK. The importer's fee assumptions are independent of yours. A configured maximum premium can lower the cap further.

The allowed return tapers from 3.5% to zero by default as the lot rises from 2% to 25% of balanced demand over the importer horizon. This ratio is **stock pressure**. For a smaller lot to set the ceiling, the source must have enough units, and the lot must clear within the independent importer horizon of seven days. The modeled sale must also meet the percentage return and earn at least 10 million ISK in total after acquisition, freight, and selling fees. You can change that minimum. The full-lot cap applies when the full lot has verified source depth. The lowest qualifying cap wins. The report shows the lot that sets it. Actual imports depend on traders' decisions and market conditions.

### Economic and market-value floors

A **floor** is the minimum acceptable listing price. Three values can set it.

- **Your explicit net floor.** Enter a minimum net amount or a unit cost with a minimum margin. If you supply both, the higher amount applies. This limit also applies to a reprice or a proposed sale after cancelling an existing order.
- **Economic floor.** The tool can defend the best verified alternative, such as a local immediate sale or, in Amarr, corporation buyback and selling into Jita bids.
- **Market-value floor.** The tool takes the lower of the recent median and the local depth anchor and applies the allowed discount. The default discount is 10%.

For a new listing, the price has to cover the required net amount after tax and the broker fee. The default assumptions for an unskilled seller in an NPC station are 7.5% sales tax and 3% broker fee. The fee has a 100 ISK minimum on a standing order. At those rates, a large lot must list at 1,005.59 ISK per unit before tick rounding to net 900 ISK. At a 1,000 ISK depth anchor and a 980 ISK median, the market-value floor is 882 ISK. The net requirement sets the higher floor, which rounds up to 1,006 ISK. A cap of 1,000 ISK blocks that listing. [CCP's broker fee and sales tax rules](https://support.eveonline.com/hc/en-us/articles/203218962-Broker-Fee-and-Sales-Tax).

**Theoretical bid depth** values each unit at the bid shown in the book. An **immediate sale quote** uses the price you submit. EVE matches eligible bids from highest to lowest, and those buyers pay your submitted ask. Suppose you have 100 units, with bids for 40 at 120 ISK and 60 at 100 ISK. The theoretical value is 10,800 ISK. One submission for all 100 at 100 ISK grosses 10,000 ISK. Two submissions, 40 at 120 ISK and then 60 at 100 ISK, can gross 10,800 ISK if the book stays as observed. [CCP's order matching rules](https://support.eveonline.com/hc/en-us/articles/203218932-Buy-and-Sell-Orders).

The model simulates one submission and tries a limited set of two-submission plans. It checks bid minimum quantities and subtracts units sold in the first submission before pricing the second. It reports covered quantity and offers a total only when the simulated orders sell the full lot. Station bids and verified ranged bids count. The tool uses system and gate-distance information for ranges that require it. Missing range evidence triggers a warning, and a possibly reachable bid can still block a standing listing that would cross it. Buyback uses the highest Jita station bid as its reference, typically at 90%, or uses a supplied quote. The reference bid can be smaller than your stock. [CCP's ESI route guide](https://developers.eveonline.com/docs/guides/route-calculation/).

The estimate for hauling your own goods to Jita charges for whole trips. For a new inventory batch, the tool shares that cost by packaged volume. If you send only some items, recalculate the freight for that shipment. Order check estimates freight for each lot on its own. Corporation buyback assumes no added freight at supported trade hubs.

## 5. Choose the price and show the alternatives

The tool considers the ceiling itself and prices just below competing asks through the depth anchor. It clips each candidate to the lowest enabled ceiling. With the local depth guard disabled, the tool can consider higher asks elsewhere in the book. A **tick** is a valid increment between market prices. In EVE the increment follows four significant digits, with 0.01 ISK as the smallest step. The tick just below 1,000 ISK is 999.90 ISK. See [CCP's market tick rules and examples](https://www.eveonline.com/news/view/broker-relations).

The tool rounds down to a valid tick, then chooses the largest increment in the 1, 2, 5 series across powers of ten that preserves a positive tick-valid price and takes off no more than another 0.5%. For example, 9,679 ISK rounds down to 9,650 ISK. The floor rounds upward. If convenience rounding would break a protection, the model keeps the original tick-valid candidate when it passes. A price must meet the enabled floors, stay within the enabled ceilings, and avoid crossing the known buy book. The tool picks the highest net candidate that fits the balanced clearance target.

In the running example, if the import cap is above 999.90 ISK and the other protections allow it, the local cap can round down to 995 ISK. At that price the 5,000 new units gross **4,975,000 ISK** and net **4,825,750 ISK** at 3% in fees. If the same units net 4,500,000 ISK from local bids, the recommendation represents about **7.24% more net proceeds**. That is a comparison between sale routes. Profit on production requires your actual cost.

The report shows the highest protected candidate that meets each scenario's target. The tool recommends the balanced price first. If it misses the target, an explicitly enabled optimistic recommendation can use the best price from the same candidate set. If both routes miss or the optimistic route is disabled, the tool can export its highest protected price with a slow-sale warning. Use `--withhold-slow` if you want to review those rows first. A price that crosses a bid, violates a floor, or lacks required data cannot use that fallback. If buyback or Jita sets the binding floor and blocks an Amarr listing, the tool can recommend that route for manual action.

The explanation shows the selected price, binding cap, fees, estimated proceeds and percentage differences versus available sale routes. Batch percentages compare the same items on both sides and show coverage when incomplete. The import stream carries only eligible standing sell prices. Review those prices in the EVE client before submitting. CCP documents the clipboard format in the [Multisell patch notes](https://www.eveonline.com/news/view/patch-notes-version-23-01). See [commands](commands.md) for what happens to a batch containing blocked items.

## Check a listing that already exists

Order check evaluates the remaining units at the current price. Cheaper asks are ahead of yours at any age. At the same price, older asks are ahead and newer asks are behind. If the tool cannot tell which was first, it counts the other ask ahead. A reprice joins the back of the queue at the new price. See the [EVE market-order matching rules](https://support.eveonline.com/hc/en-us/articles/203218932-Buy-and-Sell-Orders) and the [discussion of equal-price priority](https://forums-archive.eveonline.com/message/771787/).

The check compares clearance with your **target**, when you want the stock to sell, and the **expiry**, when the existing order ends. For example, if you have 100 units left and someone lists 300 more at your price, your estimated clearance stays the same. If they list those 300 units at a lower price, the estimate includes them ahead of yours.

Keeping an order carries no new broker fee. Repricing renews the original duration and charges a modification fee. The fee has two parts. Apply the broker rate to any increase in the remaining order's value. Then apply the broker rate, reduced by your relist discount, to the full new value of the remaining units. The tool estimates a minimum charge of 100 ISK. If you have not supplied a relist discount, it uses the standard 50% and reports that assumption. Fees paid when you created the original order are already spent. See [CCP's modification fee formula](https://www.eveonline.com/news/view/broker-relations) and [broker fees and sales tax](https://support.eveonline.com/hc/en-us/articles/203218962-Broker-Fee-and-Sales-Tax).

The check compares estimated net proceeds from keeping, repricing, selling immediately in Jita after freight, and corporation buyback. With a missed target and a reprice that meets it, the tool compares that timely reprice with qualifying cancellation alternatives. It retains the current listing as a proceeds comparison. External offers anchor the price. A cheaper price just below another of your own listings can also be a candidate. If keeping the current order would net less than your explicit limit, the tool reports that without treating the existing order as a new sale decision.

A reprice must be projected to clear before its renewed expiry. It qualifies if it improves expected net proceeds by more than the configured gain threshold, meets a missed clearance target, or addresses a current expiry risk attributable to newer orders ahead. The timing routes can give up some net proceeds to improve the chance of selling sooner.

For example, an order might need 6.46 days to clear and still have 89 days until expiry. With a five-day clearance target, moving it to a price that cuts the estimate to 0.19 days could be recommended even with a 1.31% reduction in estimated net proceeds. The order report shows that trade-off and the fee. Buy orders are monitored without sell-price recommendations.

## Freshness and follow-up

Live pricing uses ESI expiry times to decide when to refresh the cache. If required data expires before import output, the tool withholds the import and preserves any existing price file. An expired comparison quote can be dropped when pricing does not depend on it. Offline analysis and snapshot replay use recorded prices, which can differ from the live market. See [CCP's ESI caching guidance](https://developers.eveonline.com/docs/services/esi/best-practices/#caching).

The tool records recommendations and later compares them with order and wallet observations. A recommendation alone establishes neither a listing nor a fill. The tracking report distinguishes direct links to sales from inferred ones. A wallet sale must match the order price in effect at the time and fall before the order's expiry. The observations do not change the pricing assumptions automatically.

See the [configuration guide](configuration.md) for fee assumptions, targets, and price guards. The [Amarr fixture](../tests/fixtures/amarr-v2/README.md) records the historical and current price-selection expectations.
