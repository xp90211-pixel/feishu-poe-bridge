// Read only the observed plain/strong-only answer outside the Thinking block.
// Uses the first-turn inspector's narrow grammar for later topic answers.
// That inspector stays self-contained because it is also serialized on its own.
// No DOM mutation, expansion, hidden body collection, or completion decision.
export function readAttachmentPlainText(selectable,assistant=false) {
  const errors=new WeakSet();
  const require=(value,code='POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED')=>{
    if(!value){const error=new Error(code);errors.add(error);throw error;}
  };
  try {
    const has=(node,prefix)=>Array.from(node?.classList??[]).some(token=>
      token.startsWith(prefix)&&/^[A-Za-z0-9_-]+$/.test(token.slice(prefix.length)));
    const cls=(root,prefix)=>Array.from(root.querySelectorAll('[class]')).filter(n=>has(n,prefix));
    const visible=node=>{
      if(!node?.isConnected)return false;
      for(let n=node;n;n=n.parentElement) {
        const s=getComputedStyle(n),aria=n.getAttribute('aria-hidden');
        if(n.hasAttribute('hidden')||n.hasAttribute('inert')||(aria!==null&&aria!=='false')||
          s.display==='none'||['hidden','collapse'].includes(s.visibility)||s.contentVisibility==='hidden'||
          (s.opacity!==undefined&&s.opacity!==''&&Number(s.opacity)===0))return false;
      }
      return true;
    };
    const disabled=node=>node.hasAttribute('disabled')||node.disabled===true||
      (node.hasAttribute('aria-disabled')&&node.getAttribute('aria-disabled')!=='false')||
      node.closest('fieldset[disabled]')!==null;
    const role=(node,tag,prefix)=>require(node?.localName===tag&&has(node,prefix)&&visible(node));
    const one=nodes=>{require(nodes.length===1&&visible(nodes[0]));return nodes[0];};
    const children=(node,allowed)=>require(Array.from(node.childNodes).every(n=>n.nodeType===8||
      n.nodeType===3&&!n.textContent.trim()||n.nodeType===1&&allowed.includes(n))&&
      allowed.every(n=>n.parentElement===node&&visible(n)));
    role(selectable,'div','Message_selectableText__');
    const markdown=one(cls(selectable,'Markdown_markdownContainer__'));
    const prose=one(cls(markdown,'Prose_prose__'));
    role(markdown,'div','Markdown_markdownContainer__');role(prose,'div','Prose_prose__');
    children(selectable,[markdown]);children(markdown,[prose]);
    const thinking=assistant?cls(prose,'MarkdownThinkingBlock_root__'):[];
    const paragraphs=Array.from(prose.querySelectorAll('p')).filter(p=>!thinking.some(n=>n.contains(p)));
    const paragraph=paragraphs[0],strong=paragraph?.children[0];
    // Only the observed assistant <p><strong>text</strong></p> shape is added.
    // Keep user text, mixed inline content and nested/attributed markup closed.
    const singleStrong=assistant&&paragraph?.children.length===1&&strong.localName==='strong'&&
      strong.attributes.length===0&&strong.children.length===0&&visible(strong)&&
      Array.from(strong.childNodes).every(n=>n.nodeType===3)&&
      Array.from(paragraph.childNodes).every(n=>n===strong||n.nodeType===3&&!n.textContent.trim());
    require(paragraphs.length===1&&paragraphs[0].parentElement===prose&&
      (paragraphs[0].children.length===0||singleStrong)&&visible(paragraphs[0]),'POE_ATTACHMENT_ANSWER_FORMAT_UNVERIFIED');
    require(thinking.length<=1);
    if(thinking.length) {
      const node=thinking[0];
      require(prose.children[0]===node&&prose.children[1]===paragraphs[0]);
      role(node,'div','MarkdownThinkingBlock_root__');
      const [header,body]=Array.from(node.children);
      role(header,'button','MarkdownThinkingBlock_header__');children(node,body?[header,body]:[header]);
      const [label,arrow]=Array.from(header.children);
      role(label,'span','Button_label__');
      require(header.getAttribute('type')==='button'&&header.getAttribute('data-theme')==='ghost'&&
        !disabled(header)&&label.children.length===0&&label.textContent==='Thinking'&&
        arrow?.localName==='svg'&&arrow.getAttribute('class')===(body?'-rotate-180':'-rotate-90'));
      children(header,[label,arrow]);
      const [path]=Array.from(arrow.children);
      require(path?.localName==='path'&&path.getAttribute('fill')==='currentColor'&&
        typeof path.getAttribute('d')==='string'&&path.getAttribute('d').length>0);
      children(arrow,[path]);children(path,[]);
      for(const [element,allowed] of [[node,['class']],[header,['class','type','data-theme']],
        [label,['class']],[arrow,['class','xmlns','width','height','fill','viewBox','style']],[path,['fill','d']]])
        require(Array.from(element.attributes).every(a=>allowed.includes(a.name)));
      if(body) {
        // Observed 2026-09-12: blockquote, p > strong > text, then p > text.
        // Validate the boundary, never return its text or operate the control.
        role(body,'blockquote','MarkdownThinkingBlock_content__');
        const [heading,detail]=Array.from(body.children),emphasis=heading?.firstElementChild;
        require(body.children.length===2&&heading?.localName==='p'&&detail?.localName==='p');
        children(body,[heading,detail]);
        require(Array.from(body.childNodes).every(n=>n===heading||n===detail||n.nodeType===3&&!n.textContent.trim()));
        require(heading.children.length===1&&emphasis?.localName==='strong'&&detail.children.length===0);
        children(heading,[emphasis]);
        require(Array.from(heading.childNodes).every(n=>n===emphasis||n.nodeType===3&&!n.textContent.trim()));
        for(const element of [emphasis,detail])require(visible(element)&&element.textContent.trim().length>0&&
          Array.from(element.childNodes).every(n=>n.nodeType===3));
        require(Array.from(body.attributes).every(a=>a.name==='class')&&
          [heading,emphasis,detail].every(n=>n.attributes.length===0));
      }
    }
    children(prose,[...thinking,...paragraphs]);
    return {ok:true,text:paragraphs[0].textContent};
  }catch(error){
    return {ok:false,code:errors.has(error)?error.message:'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED'};
  }
}
