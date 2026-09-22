// Browser primitives only; this class carries no permission to choose files.
// Its trusted caller must bind document, lifetime, prepared bytes and one intent.
import {pageRequire} from './attachment-page-protocol.mjs';

export class FileInputTransfer {
  #realm;#get;#set;#length;#item;#dtFiles;#dtItems;#add;#dispatch;#read;#name;#size;#type;#modified;#transfer=null;#list=null;#staged=false;
  constructor(realm=globalThis) {
    this.#realm=realm;
    const getter=(prototype,key)=>Object.getOwnPropertyDescriptor(prototype,key)?.get;
    try {
      const input=Object.getOwnPropertyDescriptor(realm.HTMLInputElement.prototype,'files');
      this.#get=input.get;this.#set=input.set;
      this.#length=getter(realm.FileList.prototype,'length');this.#item=realm.FileList.prototype.item;
      this.#dtFiles=getter(realm.DataTransfer.prototype,'files');this.#dtItems=getter(realm.DataTransfer.prototype,'items');
      this.#add=realm.DataTransferItemList.prototype.add;this.#dispatch=realm.EventTarget.prototype.dispatchEvent;
      this.#read=realm.Blob.prototype.arrayBuffer;this.#name=getter(realm.File.prototype,'name');
      this.#size=getter(realm.Blob.prototype,'size');this.#type=getter(realm.Blob.prototype,'type');
      this.#modified=getter(realm.File.prototype,'lastModified');
    }catch{pageRequire(false,'FILE_INPUT_PLATFORM_UNAVAILABLE');}
    pageRequire([this.#get,this.#set,this.#length,this.#item,this.#dtFiles,this.#dtItems,this.#add,
      this.#dispatch,this.#read,this.#name,this.#size,this.#type,this.#modified].every(v=>typeof v==='function'),
      'FILE_INPUT_PLATFORM_UNAVAILABLE');
  }
  #checkInput(input) {pageRequire(input instanceof this.#realm.HTMLInputElement,'FILE_INPUT_NODE_INVALID');}
  #files(list) {
    const count=this.#length.call(list);
    pageRequire(Number.isSafeInteger(count)&&count>=0&&count<=3,'FILE_INPUT_LIST_INVALID');
    const files=Array.from({length:count},(_,i)=>this.#item.call(list,i));
    pageRequire(files.every(f=>f instanceof this.#realm.File),'FILE_INPUT_LIST_INVALID');return files;
  }
  empty(input) {this.#checkInput(input);return this.#length.call(this.#get.call(input))===0;}
  inputFiles(input) {this.#checkInput(input);return this.#files(this.#get.call(input));}
  stage(files) {
    pageRequire(!this.#staged&&Array.isArray(files)&&files.length>=1&&files.length<=3&&
      files.every(f=>f instanceof this.#realm.File),'FILE_INPUT_STAGE_INVALID');
    this.#staged=true;this.#transfer=new this.#realm.DataTransfer();
    const items=this.#dtItems.call(this.#transfer);
    for(const file of files)pageRequire(this.#add.call(items,file)!==null,'FILE_INPUT_STAGE_FAILED');
    this.#list=this.#dtFiles.call(this.#transfer);
    pageRequire(this.#files(this.#list).length===files.length,'FILE_INPUT_STAGE_FAILED');
  }
  stagedFiles() {pageRequire(this.#list!==null,'FILE_INPUT_STAGE_MISSING');return this.#files(this.#list);}
  describe(file) {return {name:this.#name.call(file),size:this.#size.call(file),type:this.#type.call(file),lastModified:this.#modified.call(file)};}
  read(file) {return this.#read.call(file);}
  assign(input) {
    this.#checkInput(input);pageRequire(this.#list!==null,'FILE_INPUT_STAGE_MISSING');this.#set.call(input,this.#list);
  }
  emit(input,type) {
    this.#checkInput(input);pageRequire(type==='input'||type==='change','FILE_INPUT_EVENT_INVALID');
    const event=new this.#realm.Event(type,{bubbles:true,composed:true});
    pageRequire(this.#dispatch.call(input,event)===true,'FILE_INPUT_EVENT_REJECTED');
  }
  release() {
    // Clearing DataTransfer.items could also change the selected FileList.
    // Drop our references; the page's selected files belong to the page now.
    this.#list=null;this.#transfer=null;
  }
}
