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

A small, cheap listing can sell before your larger batch. Pricing every unit against that listing can reduce proceeds. The tool calculates a **depth probe** at 5% of the station's external listed quantity. It rounds the probe up and limits it to your stock that needs to clear. It adds offers from the cheapest ask upward. The ask where their combined volume first reaches the probe is the **depth anchor**.

Suppose you bring 5,000 units and have 1,000 more already listed. The external book shows 100 units at 950 ISK, 4,900 at 1,000 ISK and 95,000 at 1,050 ISK. The probe is 5,000 units. The anchor is 1,000 ISK, and the **local cap** is 999.90 ISK, one valid price increment below it. The 100 cheap units still count against your estimated clearance time if your candidate price is at or above 950 ISK. The 5% probe is a rule of thumb for finding a price supported by more than a small offer. It does not estimate future sales. For background on how supply at different prices matters, see the [study of price impact and order-book depth by Cont, Kukanov, and Stoikov](https://arxiv.org/abs/1011.6402).

## 2. Compare the asking price with history

The tool uses complete UTC days. The default windows are seven recent days and 30 longer-term days. A new listing needs at least three trading days in the recent window and seven in the longer window.

The **median** is the middle value after sorting the daily average prices. It gives the model a typical recent level with less sensitivity to a single unusual day. The **median absolute deviation**, or **MAD**, measures how far a typical observation lies from its median. To find it, take the distance of each value from the median, then take the median of those distances.

For daily prices of 90, 95, 100, 105, and 200 ISK, the median is 100. The distances are 10, 5, 0, 5 and 100. Their median is 5 ISK, so the MAD is 5. The 200 ISK day is visible without making a 100 ISK swing look typical. See [NIST's guide to measures of spread](https://itl.nist.gov/div898/handbook/eda/section3/eda356.htm) for MAD, standard deviation, and the interquartile range. The interquartile range is the spread of the middle half of the sample.

The recent median sets the centre of the **historical band**. Multiply the longer-window MAD by 1.4826 to put it on a scale comparable to standard deviation for bell-shaped data. The distance from the centre to the top of the band is twice that scaled MAD, or 2% of the recent median if greater. The **historical cap** is the higher of the top of the band and 110% of the recent median. A volatile history can raise the cap. The 110% comparison provides room above the median even for flat prices. The observed band gives no probability of a future price. For the origin of the scale factor, see the [R documentation on scaled MAD](https://stat.ethz.ch/R-manual/R-devel/library/stats/html/mad.html).

For the running example, a recent median of 980 ISK and a MAD of 30 put the top of the band at 1,068.96 ISK. The 110% rule sets the historical cap at 1,078 ISK.

The **modified z-score** expresses how unusual a day's average price is relative to the longer window. Subtract the longer-window median, multiply the difference by 0.6745, and divide by MAD. The tool flags a score below −3.5 or above 3.5. If MAD is zero, the score is undefined and the tool skips that test. It also flags a recent median more than 10% away from the longer-window median or recent daily volume below half the longer-window rate. The tool keeps flagged observations because they can reflect real market changes. See [NIST's guide to detecting outliers](https://itl.nist.gov/div898/handbook/eda/section3/eda35h.htm).

The history report can show a regional volume-weighted average calculated from the published daily averages and volumes. This is an aggregate reference. The depth-weighted quotes used for Jita and local bids come from current orders. Search for regional market history in the [ESI API Explorer](https://developers.eveonline.com/api-explorer#/operations/GetMarketsRegionIdHistory) to see the source fields.

## 3. Estimate clearance time

ESI reports volume for the whole region, across buy and sell fills. An order at one station can capture only a share of that volume. The tool estimates **effective daily demand** by multiplying regional volume by a demand share and dividing by the number of days. The default conservative, balanced, and optimistic shares are 10%, 25%, and 50%. These are scenarios. The tool does not measure station demand directly or attach probabilities to the three estimates. Dividing by the full number of calendar days keeps days with no reported trades from inflating the daily estimate.

**Estimated clearance days = (your stock + competing units ahead) ÷ effective daily demand**

The tool counts cheaper and equal-priced external asks ahead of a new listing. The estimate assumes the queue and demand stay steady and your stock is priced competitively. New listings or cancellations can change the result. A lower price can move you ahead of competitors. Once the queue ahead is empty, the model gives no extra demand for a further cut.

If the region traded 280,000 units in seven days, the balanced case gives 10,000 units per day. At 995 ISK, the 100 units at 950 are ahead. Your 6,000 units plus those 100 take about **0.61 days** under that scenario. If your already-listed stock stays at different prices, the combined estimate is conditional.

## 4. Set the import ceiling and the minimum price

### Competing imports

A trader may buy at Jita, haul the goods, and sell them where prices are higher. The **import cap** estimates the local sale price at which that trader would earn the allowed return. You can configure a different reference hub.

The tool adds Jita sell offers from cheapest upward to find what the lot would cost. **Volume-weighted average price**, or **VWAP**, divides that total cost by the units bought. Buying 100 units at 700 ISK and 900 at 800 ISK costs an average of 790 ISK per unit. The reference book must have enough fresh offers for the whole lot. The lot includes the new inventory and any verified stock of the same item already listed at that station. For the general arithmetic, see [Nasdaq's equity and commodity index calculation manual](https://indexes.nasdaq.com/docs/calculation_manual_equities_and_commodities.pdf#page=6). Here the quantities come from current offers rather than recorded trades.

Next, the tool adds an acquisition fee if configured and adds freight. Together with the purchase price these give the **landed cost**. Divide that cost by the fraction left after the importer's sales tax and broker fees to get the **break-even price**. Multiply break-even by one plus the allowed return to get the import cap. The importer's fee assumptions are separate from yours. The optional maximum reference premium can set a lower cap based on the reference purchase price. With the default assumption that importers fill their DSTs with a mix of goods, freight is 52 million ISK divided by 62,500 m³, or **832 ISK per packaged m³**. A 0.19 m³ unit gets **158.08 ISK** of freight. Other goods account for the rest of the ship's capacity.

At a Jita acquisition cost of 758.29 ISK per unit, freight of 158.08 ISK and 3% combined importer selling fees, the break-even price is about 944.71 ISK. With the full 3.5% allowed return, the import cap is about **977.78 ISK**. The allowed return tapers from 3.5% to zero by default as your stock rises from 2% to 25% of balanced demand over the target window. The tool calls this ratio **stock pressure**. Divide the modeled lot by balanced demand over the target window. The ratio excludes competing stock, so changing the price cannot change the cap by changing the queue ahead. Queue size still affects clearance. The cap limits a price recommendation. It cannot say whether someone will actually import.

### Economic and market-value floors

A **floor** is the minimum acceptable listing price. The tool looks at two kinds of protection.

- **Economic floor.** Start from the highest applicable net amount you want the listing to beat. That can include selling immediately into local bids, a supplied per-unit cost or minimum, and the Amarr comparisons with corporation buyback and selling into Jita bids. Divide the net amount by the fraction left after your sales tax and broker fees.
- **Market-value floor.** Take the lower of the recent median and the local depth anchor, then apply the allowed discount. The default discount is 10%. This protects against a candidate far below both reference values.

Suppose an alternative nets 900 ISK per unit and a new listing costs 3% in combined fees. The listing must gross at least 927.84 ISK per unit before rounding to a valid tick. If the depth anchor is 1,000 ISK and the median is 980 ISK, the market-value floor is 882 ISK. The higher economic floor sets the minimum, which rounds up to 927.90 ISK. A cap of 920 ISK would block the listing.

For an immediate sale the tool starts at the highest station bid and moves down. It checks available and minimum quantities. It reports a full-lot comparison only if the lot clears through that walk. Because the walk does not backtrack, a small early fill can leave fewer units than a later bid requires. The tool can report insufficient depth even when skipping the early fill would allow the sale. Some ranged bids from elsewhere may also execute in EVE. Buyback is usually estimated at 90% of the highest eligible Jita bid, or from a quote you supply. That top bid is the buyback formula's reference and does not have to absorb the lot itself.

The estimate for hauling your own goods to Jita charges for whole trips. For a new inventory batch, the tool shares that cost by packaged volume. If you send only some items, recalculate the freight for that shipment. Order check estimates freight for each lot on its own. Corporation buyback assumes no added freight at supported trade hubs.

## 5. Choose the price and show the alternatives

The tool considers the ceiling itself and prices just below competing asks through the depth anchor. It clips each candidate to the lowest enabled ceiling. With the local depth guard disabled, the tool can consider higher asks elsewhere in the book. A **tick** is a valid increment between market prices. In EVE the increment follows four significant digits, with 0.01 ISK as the smallest step. The tick just below 1,000 ISK is 999.90 ISK. See [CCP's market tick rules and examples](https://www.eveonline.com/news/view/broker-relations).

The tool rounds down to a valid tick, then chooses the largest increment in the 1, 2, 5 series across powers of ten that preserves a positive tick-valid price and takes off no more than another 0.5%. For example, 9,679 ISK rounds down to 9,650 ISK. The floor rounds upward, so convenience rounding can cause a candidate to fail its floor. A price must meet the enabled floors, stay within the enabled ceilings, and avoid crossing the known buy book. The tool picks the highest net candidate that fits the balanced clearance target.

In the running example, if the import cap is above 999.90 ISK and the other protections allow it, the local cap can round down to 995 ISK. At that price the 5,000 new units gross **4,975,000 ISK** and net **4,825,750 ISK** at 3% in fees. If the same units net 4,500,000 ISK from local bids, the recommendation represents about **7.24% more net proceeds**. That is a comparison between sale routes. Profit on production requires your actual cost.

If no candidate clears within the balanced target, the tool tries the explicitly enabled optimistic fallback first. It tries a 4% concession from the depth anchor, bounded by the ceiling. The candidate must still meet the price protections and clear within the optimistic scenario. The concession does not increase assumed demand. If the fallback is off or fails, the tool can export the highest protected ordinary candidate with a slow-sale warning. Missing data, a bid crossing, and a floor above a ceiling do not qualify for that exception. If a buyback or Jita floor blocks an Amarr listing, the tool can recommend that route for manual action.

The explanation shows the selected price, binding cap, fees, estimated proceeds and percentage differences versus available sale routes. Batch percentages compare the same items on both sides and show coverage when incomplete. The import stream carries only eligible standing sell prices. Review those prices in the EVE client before submitting. CCP documents the clipboard format in the [Multisell patch notes](https://www.eveonline.com/news/view/patch-notes-version-23-01). See [commands](commands.md) for what happens to a batch containing blocked items.

## Check a listing that already exists

Order check evaluates the remaining units at the current price. Cheaper asks are ahead of yours at any age. At the same price, older asks are ahead and newer asks are behind. If the tool cannot tell which was first, it counts the other ask ahead. A reprice joins the back of the queue at the new price. See the [EVE market-order matching rules](https://support.eveonline.com/hc/en-us/articles/203218932-Buy-and-Sell-Orders) and the [discussion of equal-price priority](https://forums-archive.eveonline.com/message/771787/).

The check compares clearance with your **target**, when you want the stock to sell, and the **expiry**, when the existing order ends. For example, if you have 100 units left and someone lists 300 more at your price, your estimated clearance stays the same. If they list those 300 units at a lower price, the estimate includes them ahead of yours.

Keeping an order carries no new broker fee. Repricing renews the original duration and charges a modification fee. The fee has two parts. Apply the broker rate to any increase in the remaining order's value. Then apply the broker rate, reduced by your relist discount, to the full new value of the remaining units. The tool estimates a minimum charge of 100 ISK. If you have not supplied a relist discount, it assumes zero and warns. Fees paid when you created the original order are already spent. See [CCP's modification fee formula](https://www.eveonline.com/news/view/broker-relations) and [broker fees and sales tax](https://support.eveonline.com/hc/en-us/articles/203218962-Broker-Fee-and-Sales-Tax).

The check compares estimated net proceeds from keeping, repricing, selling immediately in Jita after freight, and corporation buyback. With a missed target and a reprice that meets it, the tool compares that timely reprice with qualifying cancellation alternatives. It retains the current listing as a proceeds comparison. Reprice candidates use external offers as price anchors. Other own orders can still count ahead in the queue, so the check can miss a faster price immediately below another own listing.

A reprice must be projected to clear before its renewed expiry. It qualifies if it improves expected net proceeds by more than the configured gain threshold, meets a missed clearance target, or addresses a current expiry risk attributable to newer orders ahead. The timing routes can give up some net proceeds to improve the chance of selling sooner.

For example, an order might need 6.46 days to clear and still have 89 days until expiry. With a five-day clearance target, moving it to a price that cuts the estimate to 0.19 days could be recommended even with a 1.31% reduction in estimated net proceeds. The order report shows that trade-off and the fee. Buy orders are monitored without sell-price recommendations.

## Freshness and follow-up

Live pricing uses ESI expiry times to decide when to refresh the cache. If required data expires before import output, the tool withholds the import and preserves any existing price file. An expired comparison quote can be dropped when pricing does not depend on it. Offline analysis and snapshot replay use recorded prices, which can differ from the live market. See [CCP's ESI caching guidance](https://developers.eveonline.com/docs/services/esi/best-practices/#caching).

The tool records recommendations and later compares them with order and wallet observations. A recommendation alone establishes neither a listing nor a fill. The tracking report distinguishes direct links to sales from inferred ones. A wallet sale must match the order price in effect at the time and fall before the order's expiry. The observations do not change the pricing assumptions automatically.

The [configuration guide](configuration.md) covers the targets, fee assumptions, and switches for each price guard. The [Amarr v2 fixture](../tests/fixtures/amarr-v2/README.md) records the historical batch used to check price selection. Its saved prices are regression expectations.
