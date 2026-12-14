/**
 * Serves the point-buy calculator as a standalone web app.
 * Deploy: Deploy > New deployment > Web app > Execute as "Me", Access "Anyone with the link".
 */
function doGet(e) {
  return HtmlService.createHtmlOutputFromFile('index')
    .setTitle('Custom 5e Point Buy Calculator')
    .addMetaTag('viewport', 'width=device-width, initial-scale=1');
}
