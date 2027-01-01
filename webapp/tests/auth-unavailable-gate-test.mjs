import assert from 'node:assert/strict';
import {build} from 'esbuild';
import {fileURLToPath} from 'node:url';
import {all, bundleComponent, button, langMock, mount, text} from './shallow-harness.mjs';
const h=globalThis.__authGate={status:'unavailable',retried:0};
const mocks={
 'react/jsx-runtime':`export const Fragment='fragment';export const jsx=(type,props)=>({type,props}),jsxs=jsx;`,
 'react-router-dom':`export const Navigate='navigate',useLocation=()=>({pathname:'/profile'});`,
 auth:`export const useAuth=()=>({status:globalThis.__authGate.status,retrySession:()=>globalThis.__authGate.retried++});`,
 lang:`export const useLang=()=>({appText:(ru,ba)=>globalThis.__authGate.ba?ba:ru});`
};
const b=await build({entryPoints:[fileURLToPath(new URL('../src/components/RequireAuth.tsx',import.meta.url))],bundle:true,write:false,format:'esm',platform:'node',jsx:'automatic',plugins:[{name:'boundary',setup(b){b.onResolve({filter:/.*/},a=>{const k=a.path.endsWith('/auth/AuthProvider')?'auth':a.path.endsWith('/i18n/lang')?'lang':a.path;return k in mocks?{path:k,namespace:'mock'}:null;});b.onLoad({filter:/.*/,namespace:'mock'},a=>({contents:mocks[a.path]}));}}]});
const {default:Gate}=await import('data:text/javascript;base64,'+Buffer.from(b.outputFiles[0].text).toString('base64'));
for(const ba of [false,true]){h.ba=ba;const tree=Gate({children:'PRIVATE'});assert.equal(tree.type,'div');assert.ok(!JSON.stringify(tree).includes('PRIVATE'));const button=tree.props.children.find(c=>c.type==='button');assert.equal(button.props.children,ba?'Ҡабатлау':'Повторить');button.props.onClick();}assert.equal(h.retried,2);
h.status = 'guest';
const privateContent = {type: 'p', props: {children: 'PRIVATE'}};
assert.deepEqual(Gate({children: privateContent}), {
  type: 'navigate',
  props: {to: '/login', replace: true, state: {from: '/profile'}},
}, 'A guest must receive only the login redirect, with no private children');
h.status = 'authed';
assert.equal(Gate({children: privateContent}).props.children, privateContent);

const chat = globalThis.__chatSessionGate = { status: 'unavailable', retries: 0, reads: 0 };
for (const lang of ['ru', 'ba']) {
  const Screen = await bundleComponent('src/screens/ChatInboxScreen.tsx', {
    real: ['/components/RequireAuth'],
    mocks: {
      '/i18n/lang': langMock(lang),
      'react-router-dom': 'export const Navigate = "navigate", useNavigate = () => () => {}, useLocation = () => ({pathname: "/chat"});',
      '/auth/AuthProvider': `export const useAuth = () => {
        const h = globalThis.__chatSessionGate;
        return { status: h.status, isAuthed: h.status === "authed", user: { id: 7 }, retrySession: () => { h.retries++; } };
      };`,
      '/api/chat': `export const fetchConversations = async () => {
        globalThis.__chatSessionGate.reads++;
        return [{booking_id: 5, peer_name: "Synthetic peer", route: "Сибай → Кусеево", last_message: "Synthetic message"}];
      };`,
      '/api/requests': 'export const fetchMyRequests = async () => [];',
      '/api/notifications': 'export const fetchNotifUnread = async () => 0;',
    },
  });
  const loginLabel = lang === 'ba' ? 'Инеү' : 'Войти';
  const retryLabel = lang === 'ba' ? 'Ҡабатлау' : 'Повторить';
  Object.assign(chat, { status: 'unavailable', retries: 0, reads: 0 });
  const screen = mount(Screen);
  await screen.settle();
  assert.equal(button(screen.tree, loginLabel), undefined, 'A temporary profile outage is not a guest session');
  const boundaryNode = all(screen.tree).find(node => typeof node.type === 'function');
  assert.ok(boundaryNode, 'The chat uses the session recovery boundary');
  screen.unmount();

  const boundary = mount(boundaryNode.type, boundaryNode.props);
  const unavailable = await boundary.settle();
  assert.equal(chat.reads, 0, 'Private chat is not fetched before session validation');
  button(unavailable, retryLabel).props.onClick();
  assert.equal(chat.retries, 1);
  chat.status = 'loading';
  assert.equal(boundary.render().props.role, 'status');
  assert.equal(chat.reads, 0);
  chat.status = 'authed';
  const restored = boundary.render().props.children;
  boundary.unmount();
  const inbox = mount(restored.type, restored.props);
  await inbox.settle();
  assert.equal(chat.reads, 1, 'Chat loads after the existing session recovers');
  assert.ok(all(inbox.tree).some(node => node.props.message === 'Synthetic message'));
  inbox.unmount();

  chat.status = 'guest';
  const guest = mount(Screen);
  await guest.settle();
  assert.ok(button(guest.tree, loginLabel), text(guest.tree));
  assert.equal(chat.reads, 1, 'The guest must not fetch private conversations');
  assert.ok(!all(guest.tree).some(node => node.props.message === 'Synthetic message'),
    'The guest must not render the previous conversation');
  guest.unmount();
}
console.log('Auth and chat session gates: 6 passed (RU/BA unavailable, retry, loading, restored account and guest)');
