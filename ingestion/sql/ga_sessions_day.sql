-- One day of GA sessions: the same fields as the bronze table.
SELECT
  fullVisitorId, visitId, visitNumber, visitStartTime, date, channelGrouping,
  (SELECT AS STRUCT totals.visits, totals.hits, totals.pageviews, totals.timeOnSite,
     totals.bounces, totals.transactions, totals.transactionRevenue, totals.newVisits,
     totals.totalTransactionRevenue, totals.sessionQualityDim) AS totals,
  (SELECT AS STRUCT trafficSource.referralPath, trafficSource.campaign, trafficSource.source,
     trafficSource.medium, trafficSource.keyword, trafficSource.adContent,
     trafficSource.isTrueDirect) AS trafficSource,
  (SELECT AS STRUCT device.browser, device.browserVersion, device.operatingSystem,
     device.isMobile, device.deviceCategory) AS device,
  (SELECT AS STRUCT geoNetwork.continent, geoNetwork.subContinent, geoNetwork.country,
     geoNetwork.region, geoNetwork.metro, geoNetwork.city, geoNetwork.networkDomain) AS geoNetwork,
  ARRAY(
    SELECT AS STRUCT
      h.hitNumber, h.time, h.hour, h.minute, h.isInteraction, h.isEntrance, h.isExit, h.type,
      (SELECT AS STRUCT h.page.pagePath, h.page.hostname, h.page.pageTitle,
         h.page.pagePathLevel1) AS page,
      (SELECT AS STRUCT h.transaction.transactionId, h.transaction.transactionRevenue,
         h.transaction.transactionTax, h.transaction.transactionShipping,
         h.transaction.affiliation, h.transaction.currencyCode) AS transaction,
      (SELECT AS STRUCT h.eCommerceAction.action_type, h.eCommerceAction.step,
         h.eCommerceAction.option) AS eCommerceAction,
      ARRAY(
        SELECT AS STRUCT p.productSKU, p.v2ProductName, p.v2ProductCategory, p.productVariant,
          p.productBrand, p.productRevenue, p.productPrice, p.productQuantity,
          p.productListName, p.productListPosition, p.isImpression, p.isClick
        FROM UNNEST(h.product) AS p
      ) AS product
    FROM UNNEST(hits) AS h
    ORDER BY h.hitNumber
  ) AS hits
FROM `bigquery-public-data.google_analytics_sample.ga_sessions_*`
WHERE _TABLE_SUFFIX = @suffix