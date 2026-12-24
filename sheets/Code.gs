function onOpen(){
 SpreadsheetApp.getUi().createMenu('Ledger')
   .addItem('Review selected receipt','openReview')
   .addItem('Show reviewer client ID','showClient').addToUi();
}
function showClient(){
 const payload=ScriptApp.getIdentityToken().split('.')[1];
 const claims=JSON.parse(Utilities.newBlob(Utilities.base64DecodeWebSafe(payload)).getDataAsString());
 SpreadsheetApp.getUi().alert(String(claims.aud));
}
function openReview(){
 const sheet=SpreadsheetApp.getActiveSheet(), row=sheet.getActiveCell().getRow();
 const title=sheet.getName();
 const width={'Action Required':12,'Payment Register':11,'Document Exceptions':9}[title];
 if(!width||row<2)throw Error('Select a receipt or an open document issue.');
 const values=sheet.getRange(row,1,1,width).getValues()[0];
 const [id,revision,version]=values.slice(-3);
 if(!id)throw Error('Select a populated record.');
 const doc=title==='Document Exceptions';
 const [builder,date,amount,currency,reference]=title==='Payment Register'?
   [values[1],values[0],values[2],values[3],values[4]]:
   [values[6],values[7],values[2],values[3],values[4]];
 const form=HtmlService.createTemplateFromFile('Review');
 form.record=JSON.stringify({id,revision,version,doc,builder,date,amount,currency,reference,
     summary:values.slice(0,5).join(' · ')}).replace(/</g,'\\u003c');
 SpreadsheetApp.getUi().showSidebar(form.evaluate().setTitle('Ledger · Review'));
}
function submitReview(record){
 record.spreadsheet=SpreadsheetApp.getActive().getId();
 const response=UrlFetchApp.fetch('https://builder-payment-agent.onrender.com/api/sheet-review',{
   method:'post',contentType:'application/json',payload:JSON.stringify(record),
   headers:{Authorization:'Bearer '+ScriptApp.getIdentityToken()},muteHttpExceptions:true,followRedirects:false});
 let result;
 try{result=JSON.parse(response.getContentText())}catch(error){throw Error('Check the register before retrying.')}
 if(response.getResponseCode()!==200)throw Error(result.error||'Decision not confirmed');
 return result.message;
}
