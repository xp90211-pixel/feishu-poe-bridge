// Thumbnail/posted-image shapes observed on Nano on 2026-09-10.
export function decodedImage(image,file){
  Object.defineProperties(image,{complete:{configurable:true,value:true,writable:true},
    naturalWidth:{configurable:true,value:file.width,writable:true},naturalHeight:{configurable:true,value:file.height,writable:true}});
  return image;
}
export function pngImage(document,file,posted=false){
  const image=document.createElement('img');
  image.className=posted?'FileInfo_interactiveImage__AHKat Attachments_attachment___L7ZA':'FileInfo_image__M_cAh';
  image.setAttribute('src','blob:https://poe.com/11111111-1111-4111-8111-111111111111');image.setAttribute('alt',file.name);
  if(posted)image.setAttribute('data-cdn-url','https://pfst.cf2.poecdn.net/base/image/'+'a'.repeat(64)+`?w=${file.width}&h=${file.height}&pmaid=100`);
  return decodedImage(image,file);
}
