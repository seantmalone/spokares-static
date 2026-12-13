#!/usr/bin/env node
/**
 * gen-htaccess.mjs: build site/static/.htaccess from redirects.csv (the map of
 * the old Joomla site's addresses, from the spokane_ares research) and
 * repoint.csv (where each old page's content lives now). Node standard
 * library only. The output is committed; re-run after editing either CSV.
 *
 *   node site/tools/redirects/gen-htaccess.mjs           write site/static/.htaccess
 *   node site/tools/redirects/gen-htaccess.mjs --check   fail if it is out of date
 *   node site/tools/redirects/gen-htaccess.mjs --list    print old-path<TAB>status<TAB>target
 *   flags: --no-headers (leave out the response headers), --no-qsd (no QSD flag)
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname( fileURLToPath( import.meta.url ) );
const repo = path.resolve( here, '../../..' );
const csvPath = path.join( here, 'redirects.csv' );
const repointPath = path.join( here, 'repoint.csv' );
const outPath = path.join( repo, 'site/static/.htaccess' );
const check = process.argv.includes( '--check' );
const headers = ! process.argv.includes( '--no-headers' );
const qsd = ! process.argv.includes( '--no-qsd' );

/** Minimal RFC 4180 CSV parser (quotes, doubled quotes, commas and newlines in quotes). */
function parseCsv( text ) {
	const rows = [];
	let row = [];
	let field = '';
	let quoted = false;
	for ( let i = 0; i < text.length; i++ ) {
		const c = text[ i ];
		if ( quoted ) {
			if ( c === '"' && text[ i + 1 ] === '"' ) {
				field += '"';
				i++;
			} else if ( c === '"' ) {
				quoted = false;
			} else {
				field += c;
			}
		} else if ( c === '"' ) {
			quoted = true;
		} else if ( c === ',' ) {
			row.push( field );
			field = '';
		} else if ( c === '\n' || c === '\r' ) {
			if ( c === '\r' && text[ i + 1 ] === '\n' ) {
				i++;
			}
			row.push( field );
			rows.push( row );
			row = [];
			field = '';
		} else {
			field += c;
		}
	}
	if ( field !== '' || row.length ) {
		row.push( field );
		rows.push( row );
	}
	const [ head, ...body ] = rows.filter( ( r ) => r.length > 1 || r[ 0 ] !== '' );
	return body.map( ( r ) => Object.fromEntries( head.map( ( h, i ) => [ h.trim(), ( r[ i ] ?? '' ).trim() ] ) ) );
}

/** Decode the path; sort the decoded query pairs. */
function keyOf( oldPath ) {
	const q = oldPath.indexOf( '?' );
	const rawPath = q === -1 ? oldPath : oldPath.slice( 0, q );
	const rawQuery = q === -1 ? '' : oldPath.slice( q + 1 );
	let p;
	try {
		p = decodeURIComponent( rawPath );
	} catch {
		p = rawPath;
	}
	const pairs = rawQuery.split( '&' ).filter( Boolean ).map( ( x ) => {
		try {
			return decodeURIComponent( x.replace( /\+/g, ' ' ) );
		} catch {
			return x;
		}
	} );
	pairs.sort();
	return pairs.length ? `${ p }?${ pairs.join( '&' ) }` : p;
}

/** Escape a literal for use inside a rewrite pattern. */
function rx( s ) {
	return s.replace( /[.*+?^${}()|[\]\\]/g, '\\$&' ).replace( / /g, '\\ ' );
}

/** One rule: optional query conditions, then the RewriteRule. */
function rule( key, status, target ) {
	const q = key.indexOf( '?' );
	const p = ( q === -1 ? key : key.slice( 0, q ) ).replace( /^\//, '' );
	const pairs = q === -1 ? [] : key.slice( q + 1 ).split( '&' );
	const out = [];
	for ( const pair of pairs ) {
		// The server compares the raw query string, so match the encoded form too.
		const enc = encodeURIComponent( pair ).replace( /%3D/, '=' ).replace( /%20/g, '(%20|\\+)' );
		const forms = enc === pair ? rx( pair ) : `(${ rx( pair ) }|${ enc })`;
		out.push( `RewriteCond %{QUERY_STRING} (^|&)${ forms }(&|$)` );
	}
	if ( q === -1 ) {
		out.push( 'RewriteCond %{QUERY_STRING} ^$' );
	}
	const pattern = `^${ rx( p ) }$`;
	if ( status === 410 ) {
		out.push( `RewriteRule ${ pattern } - [G]` );
	} else if ( qsd ) {
		out.push( `RewriteRule ${ pattern } ${ target } [R=301,L,NE,QSD]` );
	} else {
		const [ base, frag ] = target.split( '#' );
		out.push( `RewriteRule ${ pattern } ${ base }?${ frag ? '#' + frag : '' } [R=301,L,NE]` );
	}
	return out.join( '\n' );
}

const rows = parseCsv( fs.readFileSync( csvPath, 'utf8' ) );
const repoint = new Map( parseCsv( fs.readFileSync( repointPath, 'utf8' ) ).map( ( r ) => [ r.d15_target, r.new_target ] ) );
const map = new Map();
const problems = [];
for ( const r of rows ) {
	const old = r.old_path;
	if ( ! old || old.startsWith( 'host:' ) || ! old.startsWith( '/' ) ) {
		continue;
	}
	if ( r.status === '410' ) {
		map.set( keyOf( old ), [ 410, '' ] );
	} else if ( r.status === '301' ) {
		const target = repoint.get( r.target );
		if ( ! target ) {
			problems.push( `no re-point for "${ r.target }" (from ${ old })` );
		} else if ( keyOf( old ) !== target.split( '#' )[ 0 ] ) {
			map.set( keyOf( old ), [ 301, target ] );
		}
	}
}

const keys = [ ...map.keys() ].sort();
if ( process.argv.includes( '--list' ) ) {
	for ( const k of keys ) {
		const [ status, target ] = map.get( k );
		console.log( `${ encodeURI( k ) }\t${ status }\t${ target }` );
	}
	process.exit( 0 );
}
const n301 = keys.filter( ( k ) => map.get( k )[ 0 ] === 301 ).length;
const lines = [
	'# GENERATED by site/tools/redirects/gen-htaccess.mjs. Do not edit by hand;',
	'# edit site/tools/redirects/redirects.csv or repoint.csv and re-run.',
	`# ${ n301 } redirects (301), ${ keys.length - n301 } gone (410).`,
	'',
	'Options -Indexes',
	'ErrorDocument 404 /404.html',
	'',
	'RewriteEngine On',
	'',
	'# Old addresses of the previous site.',
	...keys.map( ( k ) => rule( k, ...map.get( k ) ) ),
	'',
	'# Anything else from the previous site is gone.',
	'RewriteRule ^index\\.php(/|$) - [G]',
	'RewriteCond %{QUERY_STRING} (^|&)option=com_',
	'RewriteRule ^ - [G]',
	'',
];
if ( headers ) {
	lines.push(
		'<IfModule mod_headers.c>',
		'Header always set X-Content-Type-Options "nosniff"',
		'Header always set Referrer-Policy "strict-origin-when-cross-origin"',
		'Header always set X-Frame-Options "DENY"',
		'Header always set Strict-Transport-Security "max-age=86400"',
		"Header always set Content-Security-Policy \"default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; base-uri 'self'; form-action 'none'; frame-ancestors 'none'\"",
		'<FilesMatch "\\.(woff2|png|jpg|svg|css|js)$">',
		'Header set Cache-Control "public, max-age=604800"',
		'</FilesMatch>',
		'</IfModule>',
		''
	);
}
const out = lines.join( '\n' );
if ( problems.length ) {
	console.error( problems.join( '\n' ) );
}
if ( check ) {
	const current = fs.existsSync( outPath ) ? fs.readFileSync( outPath, 'utf8' ) : '';
	if ( current !== out ) {
		console.error( '.htaccess is out of date: run node site/tools/redirects/gen-htaccess.mjs' );
		process.exit( 1 );
	}
	console.log( '.htaccess is up to date.' );
	process.exit( problems.length ? 1 : 0 );
}
fs.writeFileSync( outPath, out );
console.log( `Wrote site/static/.htaccess: ${ n301 } × 301, ${ keys.length - n301 } × 410.` );
process.exit( problems.length ? 1 : 0 );
