// Locate the document part using the ZIP central directory, including archives
// whose local entry headers omit the compressed size.
export async function extractDocx(file) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  const zip = new DataView(bytes.buffer);
  const invalidFile = () => new Error("Could not read this Word document. Try a .docx saved by Word, or paste its text.");
  const decoder = new TextDecoder();
  let directoryEnd = bytes.length - 22;
  const earliestDirectoryEnd = Math.max(0, directoryEnd - 65535);
  for (; directoryEnd >= earliestDirectoryEnd; directoryEnd -= 1) {
    if (zip.getUint32(directoryEnd, true) === 0x06054b50 &&
        directoryEnd + 22 + zip.getUint16(directoryEnd + 20, true) === bytes.length) break;
  }
  if (directoryEnd < earliestDirectoryEnd) throw invalidFile();

  const entryCount = zip.getUint16(directoryEnd + 10, true);
  let entry = zip.getUint32(directoryEnd + 16, true);
  for (let index = 0; index < entryCount; index += 1) {
    if (entry + 46 > directoryEnd || zip.getUint32(entry, true) !== 0x02014b50) throw invalidFile();
    const fileNameLength = zip.getUint16(entry + 28, true);
    const name = decoder.decode(bytes.subarray(entry + 46, entry + 46 + fileNameLength));
    if (name === "word/document.xml") {
      const method = zip.getUint16(entry + 10, true);
      const compressedSize = zip.getUint32(entry + 20, true);
      const size = zip.getUint32(entry + 24, true);
      const header = zip.getUint32(entry + 42, true);
      if (size > 10 * 1024 * 1024 || header + 30 > entry ||
          zip.getUint32(header, true) !== 0x04034b50 || ![0, 8].includes(method)) throw invalidFile();
      const offset = header + 30 + zip.getUint16(header + 26, true) + zip.getUint16(header + 28, true);
      if (offset + compressedSize > entry) throw invalidFile();
      const data = bytes.subarray(offset, offset + compressedSize);
      let xmlText;
      if (method === 8) {
        const reader = new Blob([data]).stream().pipeThrough(new DecompressionStream("deflate-raw")).getReader();
        const chunks = [];
        let length = 0;
        for (let result = await reader.read(); !result.done; result = await reader.read()) {
          length += result.value.length;
          if (length > size) {
            await reader.cancel();
            throw invalidFile();
          }
          chunks.push(result.value);
        }
        xmlText = await new Blob(chunks).text();
      } else {
        xmlText = decoder.decode(data);
      }
      const xml = new DOMParser().parseFromString(xmlText, "application/xml");
      if (xml.querySelector("parsererror")) throw invalidFile();
      return Array.from(xml.getElementsByTagNameNS("*", "p"), paragraph =>
        Array.from(paragraph.getElementsByTagNameNS("*", "t"), node => node.textContent).join("")
      ).filter(Boolean).join("\n");
    }
    entry += 46 + fileNameLength + zip.getUint16(entry + 30, true) + zip.getUint16(entry + 32, true);
  }
  throw invalidFile();
}
