// Independent cookie wire assertions for the cutover contract.
export async function fixtureSession(name, token) {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode('sy-session-cookie-v1\0'+token));
  const tag = Array.from(new Uint8Array(digest).slice(0,16), x => x.toString(16).padStart(2,'0')).join('');
  return name + '-' + tag + '=' + encodeURIComponent(token) + '; __Host-SingYinSessionChoice=' + tag;
}
export async function issuedSession(response, name) {
  const issued = response.headers.getSetCookie().filter(x => !x.includes('Max-Age=0;'));
  if (issued.length !== 2 || !issued.every(x => x.includes('Path=/; HttpOnly; Secure; SameSite=Lax') && x.includes('Expires=') && !x.includes('Domain='))) {
    throw Error('Unexpected session cookie attributes');
  }
  const pair=issued.find(x=>x.startsWith(name+'-'));
  if (!pair) throw Error('Missing current credential');
  const token=decodeURIComponent(pair.split(';')[0].split('=')[1]);
  const header=await fixtureSession(name,token);
  if (!token || !header.split('; ').every(x=>issued.some(line=>line.startsWith(x+';')))) throw Error('Current generation mismatch');
  return {header, token};
}
