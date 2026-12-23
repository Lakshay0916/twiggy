// Pure text helpers for voice (no DOM, so `npm test` runs them in Node).
//
// romanize(): Chrome's hi-IN speech recognition writes Hindi in Devanagari ("हाँ कर दो"), but
// Genie reads Hinglish in Latin script, and its yes/no gate is an exact allow-list of Latin
// phrases ("haan kar do"). So what the mic hears is romanized before it is sent: common words
// from a table, anything else letter by letter. The text is then sent like typed text: a
// spoken "yes" goes through the same confirmation gate as a typed or clicked one.
//
// speakable(): Genie's replies are written for the screen (**bold**, bullets, ₹, order ids);
// this is the version read aloud.

const WORDS: Record<string, string> = {
  // the confirmation gate's words (genie/confirm.py) must come out exactly as it lists them
  हाँ: "haan", हां: "haan", हा: "haan", जी: "ji", नहीं: "nahi", नही: "nahi", ना: "na",
  कर: "kar", दो: "do", दे: "de", करो: "karo", करना: "karna", दीजिए: "dijiye", दीजिये: "dijiye",
  ठीक: "theek", है: "hai", हैं: "hain", बिल्कुल: "bilkul", बिलकुल: "bilkul", पक्का: "pakka",
  चलेगा: "chalega", मत: "mat", रुको: "ruko", अभी: "abhi", भेज: "bhej", मंगवा: "mangwa",
  मँगवा: "mangwa", मंगा: "manga", मँगा: "manga", सही: "sahi", अच्छा: "accha", रहने: "rehne",
  छोड़ो: "chhodo", ओके: "ok", यस: "yes", नो: "no", कैंसिल: "cancel",
  // ordering words the slot extractor knows (genie/slots.py)
  कुछ: "kuch", चाहिए: "chahiye", के: "ke", की: "ki", का: "ka", अंदर: "andar", तक: "tak",
  से: "se", कम: "kam", में: "mein", वाला: "wala", वाली: "wali", मंगाओ: "mangao",
  मँगाओ: "mangao", मुझे: "mujhe", मेरा: "mera", वही: "wahi", हमेशा: "hamesha", ऑर्डर: "order",
  आर्डर: "order", दिखाओ: "dikhao", और: "aur", या: "ya", बिना: "bina", तीखा: "teekha",
  मिनट: "minute", रुपये: "rupaye", रुपए: "rupaye", पनीर: "paneer", अंडा: "anda",
};

const VOWELS: Record<string, string> = {
  अ: "a", आ: "aa", इ: "i", ई: "ee", उ: "u", ऊ: "oo", ऋ: "ri", ए: "e", ऐ: "ai", ओ: "o", औ: "au",
  ऑ: "o",
};
const SIGNS: Record<string, string> = {
  "ा": "aa", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo", "ृ": "ri", "े": "e", "ै": "ai",
  "ो": "o", "ौ": "au", "ॉ": "o",
};
const CONSONANTS: Record<string, string> = {
  क: "k", ख: "kh", ग: "g", घ: "gh", ङ: "n", च: "ch", छ: "chh", ज: "j", झ: "jh", ञ: "n",
  ट: "t", ठ: "th", ड: "d", ढ: "dh", ण: "n", त: "t", थ: "th", द: "d", ध: "dh", न: "n",
  प: "p", फ: "ph", ब: "b", भ: "bh", म: "m", य: "y", र: "r", ल: "l", व: "v", श: "sh",
  ष: "sh", स: "s", ह: "h",
};
const NUKTA: Record<string, string> = { क: "q", ख: "kh", ग: "gh", ज: "z", ड: "r", ढ: "rh", फ: "f" };
const VIRAMA = "्";
const NASAL = new Set(["ं", "ँ"]);
const DEVANAGARI = /[ऀ-ॿ]/;

/** One Devanagari word, letter by letter, dropping the word-final inherent "a". */
function romanizeWord(word: string): string {
  const out: string[] = [];
  const chars = [...word.normalize("NFD")];
  for (let i = 0; i < chars.length; i++) {
    const c = chars[i];
    if (c in CONSONANTS) {
      let sound = CONSONANTS[c];
      if (chars[i + 1] === "़") {
        sound = NUKTA[c] ?? sound;
        i++;
      }
      const next = chars[i + 1];
      if (next === VIRAMA) {
        i++;
        out.push(sound);
      } else if (next && next in SIGNS) {
        i++;
        out.push(sound + SIGNS[next]);
      } else {
        out.push(sound + "a"); // the inherent vowel
      }
    } else if (c in VOWELS) {
      out.push(VOWELS[c]);
    } else if (NASAL.has(c)) {
      out.push("n");
    } else if (c === "ः") {
      out.push("h");
    } else if (c >= "०" && c <= "९") {
      out.push(String(c.charCodeAt(0) - "०".charCodeAt(0)));
    } else if (c !== "़") {
      out.push(c);
    }
  }
  let s = out.join("");
  if (s.length > 2 && s.endsWith("a") && !s.endsWith("aa") && !/[aeiou]a$/.test(s)) s = s.slice(0, -1);
  return s;
}

/** Devanagari words to Latin Hinglish; Latin text, numbers and punctuation pass through. */
export function romanize(text: string): string {
  if (!DEVANAGARI.test(text)) return text;
  return text
    .split(/(\s+)/)
    .map((token) => {
      const m = /^([ऀ-ॿ]+)(.*)$/u.exec(token);
      if (!m) return token;
      const [, word, rest] = m;
      return (WORDS[word] ?? romanizeWord(word)) + rest;
    })
    .join("")
    .replace(/।/g, ".");
}

/** A reply as it should be read aloud: no markdown, ids or emoji; ₹ and × said in words. */
export function speakable(text: string): string {
  return text
    .replace(/\((?:order|ref) [0-9a-f]{6,}[^)]*\)/gi, "") // "(order db835099; you can cancel …)"
    .replace(/\*\*|__|`/g, "")
    .replace(/^\s*[•\-*]\s*/gm, "")
    .replace(/(\d+)\s*×\s*/g, "$1 ")
    .replace(/₹\s?([\d,]+(?:\.\d+)?)/g, (_, n: string) => `${n.replace(/,/g, "")} rupees`)
    .replace(/\s*·\s*/g, ", ")
    .replace(/\bmin\b/g, "minutes")
    .replace(/[\p{Extended_Pictographic}️]/gu, "")
    .replace(/([:,;])\s*\n+/g, "$1 ")
    .replace(/\n+/g, ". ")
    .replace(/\s{2,}/g, " ")
    .replace(/\.\s*\./g, ".")
    .trim();
}
