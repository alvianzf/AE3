<?php
/**
 * Fallback template. Every public page has its own page-{slug}.php, so this
 * only renders if a post/page is added in wp-admin without one.
 */
get_header(); ?>
<section class="section svelte-13wmnd"><div class="container">
<?php while ( have_posts() ) : the_post(); ?>
  <h1 class="svelte-13wmnd"><?php the_title(); ?></h1>
  <div><?php the_content(); ?></div>
<?php endwhile; ?>
</div></section>
<?php get_footer(); ?>
